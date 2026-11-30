//! Background unread scan (ADR-0114) and startup cleanup of removed ADR-0139 artifacts.

use std::{
    fs,
    path::Path,
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::{Duration, Instant},
};

use tauri::{AppHandle, Manager};

use super::Terminals;
use super::unread::{self, UnreadNotice};

static STOP: AtomicBool = AtomicBool::new(false);

#[derive(Default)]
pub(super) struct WakeupState {
    pub(super) unread: unread::Tracker,
}

fn remove_legacy_path(path: &Path) {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return;
    };
    if meta.file_type().is_symlink() || !meta.file_type().is_dir() {
        // Windows removes a directory symlink only as a directory, never following it.
        let _ = fs::remove_file(path).or_else(|_| fs::remove_dir(path));
    } else {
        let _ = fs::remove_dir_all(path);
    }
}

pub(super) fn cleanup_legacy_artifacts(config_dir: &Path, data_root: &Path, preview: bool) {
    remove_legacy_path(&config_dir.join("derived-launches.json"));
    // A preview shares the installed app's data root and never writes it.
    if !preview {
        remove_legacy_path(&data_root.join("push"));
    }
}

pub(super) fn start(app: AppHandle) {
    STOP.store(false, Ordering::SeqCst);
    let root = crate::data_files::data_root();
    cleanup_legacy_artifacts(&crate::preferences::dir(), &root, crate::PREVIEW);
    let terminals = app.state::<Terminals>().inner().clone();
    thread::spawn(move || {
        let mut state = WakeupState::default();
        while !STOP.load(Ordering::SeqCst) {
            let now = Instant::now();
            scan_with(&terminals, &root, &mut state, now, |notice| {
                crate::alerts::notify_unread(&app, notice.count);
            });
            thread::sleep(Duration::from_millis(250));
        }
    });
}

pub(super) fn shutdown() {
    STOP.store(true, Ordering::SeqCst);
}

pub(super) fn scan_with(
    terminals: &Terminals,
    root: &Path,
    state: &mut WakeupState,
    now: Instant,
    notify: impl FnMut(UnreadNotice),
) {
    let chats = super::links::chats(root, &terminals.live_pids());
    let links = chats
        .into_iter()
        .filter_map(|(id, keys)| Some((id, keys.into_iter().next_back()?)))
        .collect();
    let raw = unread::inboxes(root);
    state.unread.scan(terminals, &links, &raw, now, notify);
}

#[cfg(test)]
mod tests;
