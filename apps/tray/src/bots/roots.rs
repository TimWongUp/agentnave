//! The specialist root and the guarded move into `bots.json` v3 (ADR-0153).
//!
//! v3 names one chosen root in `bots.json` and carries no per-Bot `dir`. Reaching v3, or
//! switching to another root, copies Bot homes into the target inside the update guard's
//! write-quiescence window while `bots-migration.json` sits in the data root: as long as that
//! file exists the service refuses Bot asset writes and new starts. The switch itself is the
//! atomic `bots.json` write; source folders are never removed. A move cut short leaves the marker
//! behind and the tray settles it on the next start: a committed `bots.json` keeps the copy, any
//! other state drops only what the move itself created and keeps the old root.

use super::store::{
    self, StoreError, check_no_escaping_symlinks, dirs_overlap, dirs_same, plain_dir,
};
use super::{BotsFile, absolute};
use crate::data_files::{create_private_dir, write_atomic};
use crate::memory::relocate::copy_verified;
use crate::preferences::general::text;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

/// The `bots.json` version this tray writes; the service and every connected host must report
/// exactly this integer `bots_version` before the tray upgrades or switches roots.
pub(crate) const BOTS_VERSION: u8 = 3;
pub(crate) const MIGRATION_FILE: &str = "bots-migration.json";
const MARKER_VERSION: u8 = 1;
/// How long the tray waits for the service's last in-flight asset write (its own lock wait is
/// the same 5 s) before giving up without changing anything.
const ASSETS_LOCK_WAIT: Duration = if cfg!(test) {
    Duration::from_millis(300)
} else {
    Duration::from_secs(5)
};
const ASSETS_LOCK_POLL: Duration = Duration::from_millis(50);

/// The specialist-assets lock shared with the service (`bot_memory.bot_assets_fence`):
/// `<data_root>/locks/bots/assets.lock`, never removed. Both sides take an exclusive,
/// non-blocking OS lock — `flock(LOCK_EX|LOCK_NB)` on Unix; on Windows the service locks byte 0
/// with `msvcrt.locking` and std's `LockFileEx` here covers the whole file, so the two always
/// conflict — and re-check on Unix that the locked handle still names the path. The service
/// checks `bots-migration.json` only after taking it, so once the tray has written the marker and
/// then holds this lock, the last in-flight service write has finished and no new one starts.
/// Lock order is one-way: the tray takes the store mutex, then this lock; the service takes this
/// lock, then a Bot directory lock, and never waits on the tray, so there is no cycle.
pub(crate) struct AssetsLock {
    _file: fs::File,
}

fn assets_lock_path(data_root: &Path) -> PathBuf {
    data_root.join("locks").join("bots").join("assets.lock")
}

fn open_assets_lock(path: &Path) -> std::io::Result<fs::File> {
    let mut options = fs::OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        // Not a reparse point; share read and write, as the service opens it with "a+b".
        options.custom_flags(0x0020_0000).share_mode(3);
    }
    options.open(path)
}

/// One attempt: `Ok(None)` when another holder has it.
fn try_assets_lock(path: &Path) -> Result<Option<fs::File>, String> {
    for _ in 0..5 {
        let mut file = open_assets_lock(path).map_err(|err| {
            format!(
                "{}{err}",
                text(
                    "无法打开员工资产锁：",
                    "Cannot open the Specialist asset lock: "
                )
            )
        })?;
        let opened = file.metadata().map_err(|err| {
            format!(
                "{}{err}",
                text(
                    "无法检查员工资产锁：",
                    "Cannot inspect the Specialist asset lock: "
                )
            )
        })?;
        if !opened.is_file() || !store::plain_entry(&opened) {
            return Err(text(
                "员工资产锁不是普通文件",
                "The Specialist asset lock is not a regular file",
            )
            .into());
        }
        // The service's Windows lock needs a byte to lock; seed it as the service does.
        if opened.len() == 0 {
            use std::io::Write;
            let _ = file.write_all(b"0").and_then(|()| file.flush());
        }
        match file.try_lock() {
            Ok(()) => {}
            Err(fs::TryLockError::WouldBlock) => return Ok(None),
            Err(fs::TryLockError::Error(err)) => {
                return Err(format!(
                    "{}{err}",
                    text(
                        "无法获取员工资产锁：",
                        "Cannot acquire the Specialist asset lock: "
                    )
                ));
            }
        }
        let Ok(current) = fs::symlink_metadata(path) else {
            continue;
        };
        if !current.is_file() || !store::plain_entry(&current) {
            return Err(text(
                "员工资产锁不是普通文件",
                "The Specialist asset lock is not a regular file",
            )
            .into());
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            if (opened.dev(), opened.ino()) != (current.dev(), current.ino()) {
                continue;
            }
        }
        return Ok(Some(file));
    }
    Ok(None)
}

impl AssetsLock {
    /// Wait up to `wait` for the shared lock; a lock still busy after that is an unconfirmed
    /// quiet state and the caller stops without writing.
    pub(crate) fn acquire(data_root: &Path, wait: Duration) -> Result<Self, StoreError> {
        let path = assets_lock_path(data_root);
        let dir = path.parent().unwrap_or(data_root);
        for part in [data_root.join("locks"), dir.to_path_buf()] {
            if fs::symlink_metadata(&part).is_ok_and(|meta| !store::plain_entry(&meta)) {
                return Err(conflict(text(
                    "锁目录不能是符号链接",
                    "The lock directory cannot be a symlink",
                )));
            }
        }
        create_private_dir(dir).map_err(|err| {
            StoreError::internal(format!(
                "{}{err}",
                text("无法创建锁目录：", "Cannot create the lock directory: ")
            ))
        })?;
        let deadline = Instant::now() + wait;
        loop {
            match try_assets_lock(&path) {
                Ok(Some(file)) => return Ok(Self { _file: file }),
                Ok(None) if Instant::now() < deadline => thread::sleep(ASSETS_LOCK_POLL),
                Ok(None) => {
                    return Err(conflict(text(
                        "员工资产仍有在途写入，未能确认静止，本次未做任何改动；请稍后重试",
                        "Specialist assets may still be in use. No changes were made. Try again later",
                    )));
                }
                Err(error) => return Err(conflict(error)),
            }
        }
    }

    /// The lock for a tray-side Bot asset write outside a move.
    pub(crate) fn for_write(data_root: &Path) -> Result<Self, StoreError> {
        Self::acquire(data_root, ASSETS_LOCK_WAIT)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Marker {
    version: u8,
    from_version: u8,
    source_root: String,
    target_root: String,
    /// Every top-level path this move creates; the only paths a rollback may remove.
    created: Vec<String>,
    pid: u32,
    started_ms: u64,
}

fn marker_path(data_root: &Path) -> PathBuf {
    data_root.join(MIGRATION_FILE)
}

/// Whether a move marker (or anything in its place) exists.
pub(crate) fn marker_present(data_root: &Path) -> bool {
    fs::symlink_metadata(marker_path(data_root)).is_ok()
}

/// Why Bot writes and new Bot work stay paused, while a move marker exists.
pub(crate) fn blocking_message(data_root: &Path) -> Option<String> {
    marker_present(data_root).then(|| {
        text(
            "专业员工根目录正在迁移或上次迁移未核验完成，已暂停员工资产写入与新的员工任务；托盘核验后自动恢复",
            "The Specialist root is being moved or a previous move is awaiting verification. Asset writes and new Specialist tasks will resume automatically after the tray app verifies the move",
        ).to_owned()
    })
}

/// The specialist root in effect for display: the v3 `root`, else the default (also when
/// `bots.json` is unreadable; checks use [`check_clear_of_specialists`], which fails closed).
pub(crate) fn current_root(data_root: &Path, home: &Path) -> PathBuf {
    store::read_bots(data_root).map_or_else(
        |_| store::default_bots_root_in(home),
        |file| file.bots_root(home),
    )
}

/// Refuse a general-memory root that is, contains or sits inside the specialist root or any
/// legacy Bot home. Fails closed while a move is open or `bots.json` cannot be read, since the
/// specialist root is then unknown. Callers hold the store's write lock (taken before
/// `memory::sync_lock`), so a root switch cannot run between this check and the save.
pub(crate) fn check_clear_of_specialists(
    data_root: &Path,
    home: &Path,
    candidate: &Path,
) -> Result<(), String> {
    if let Some(message) = blocking_message(data_root) {
        return Err(message);
    }
    let file = store::read_bots(data_root).map_err(|err| {
        format!(
            "{}{}",
            text(
                "无法确认专业员工根目录，暂不能更改通用记忆根：",
                "Cannot change the General memory root until the Specialist root can be verified: "
            ),
            err.message
        )
    })?;
    let mut homes = vec![file.bots_root(home)];
    homes.extend(
        file.bots
            .iter()
            .filter_map(|bot| bot.legacy_dir.as_deref())
            .map(PathBuf::from)
            .filter(|dir| dir.is_absolute()),
    );
    if homes.iter().any(|dir| dirs_overlap(candidate, dir)) {
        return Err(text(
            "通用记忆根不能与专业员工根目录或员工目录相同或互相包含",
            "The General memory root must not overlap the Specialist root or any Specialist directory",
        ).into());
    }
    Ok(())
}

fn other_live_pid(pid: u32) -> bool {
    pid != std::process::id() && crate::update::guard::pid_alive(pid) != Some(false)
}

/// Remove what a move created: only direct children of its target root, so a damaged or
/// hand-edited marker can never point a rollback elsewhere.
fn remove_created(target_root: &str, created: &[String]) {
    let target = Path::new(target_root);
    if !target.is_absolute() {
        return;
    }
    for raw in created {
        let path = Path::new(raw);
        if path.parent() != Some(target) || path.file_name().is_none() {
            continue;
        }
        match fs::symlink_metadata(path) {
            Ok(meta) if meta.is_dir() && store::plain_entry(&meta) => {
                let _ = fs::remove_dir_all(path);
            }
            Ok(meta) if meta.is_file() && store::plain_entry(&meta) => {
                let _ = fs::remove_file(path);
            }
            _ => {}
        }
    }
}

/// Settle a move marker left by an earlier run. `Ok(None)`: nothing to do. `Ok(Some(note))`:
/// settled and removed. `Err`: kept, because the state could not be verified.
/// Callers hold the store's write lock (or run before anything else touches Bots).
pub(crate) fn recover(data_root: &Path) -> Result<Option<String>, String> {
    let path = marker_path(data_root);
    let Ok(meta) = fs::symlink_metadata(&path) else {
        return Ok(None);
    };
    if !meta.is_file() || !store::plain_entry(&meta) {
        return Err(text(
            &format!("{MIGRATION_FILE} 不是普通文件，无法核验，请人工检查"),
            &format!(
                "Cannot verify {MIGRATION_FILE} because it is not a regular file. Check it manually"
            ),
        )
        .to_owned());
    }
    let marker: Marker = fs::read_to_string(&path)
        .ok()
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .filter(|marker: &Marker| marker.version == MARKER_VERSION)
        .ok_or_else(|| {
            text(
                &format!("{MIGRATION_FILE} 格式不明，无法核验，请人工检查"),
                &format!("Unknown format in {MIGRATION_FILE}. Check the file manually"),
            )
            .to_owned()
        })?;
    if other_live_pid(marker.pid) {
        return Err(text(
            "另一进程仍在迁移专业员工根目录",
            "Another process is still moving the Specialist root",
        )
        .into());
    }
    let _lock = AssetsLock::acquire(data_root, ASSETS_LOCK_WAIT).map_err(|err| err.message)?;
    let file = store::read_bots(data_root).map_err(|err| {
        text(
            &format!(
                "无法核验未完成的员工根目录迁移：{}；原目录 {} 保留",
                err.message, marker.source_root
            ),
            &format!(
                "Cannot verify the interrupted Specialist root migration: {}. The original directory {} was kept",
                err.message, marker.source_root
            ),
        ).to_owned()
    })?;
    let committed = committed_to(&file, &marker.target_root);
    if !committed {
        remove_created(&marker.target_root, &marker.created);
    }
    fs::remove_file(&path).map_err(|err| {
        text(
            &format!("无法清除 {MIGRATION_FILE}：{err}"),
            &format!("Cannot remove {MIGRATION_FILE}: {err}"),
        )
        .to_owned()
    })?;
    Ok(Some(if committed {
        format!("Specialist root switched to {}", marker.target_root)
    } else {
        format!(
            "Rolled back the incomplete Specialist root migration. The original directory {} is still in use",
            marker.source_root
        )
    }))
}

/// Whether `bots.json` already names `target_root` as its v3 root: the move's commit point.
fn committed_to(file: &BotsFile, target_root: &str) -> bool {
    file.version == BOTS_VERSION && file.root.as_deref() == Some(target_root)
}

/// The start-up entry: settles a marker an interrupted move left behind.
pub(crate) fn run(data_root: &Path) {
    let _guard = store::writing();
    match recover(data_root) {
        Ok(Some(note)) => eprintln!("{note}"),
        Ok(None) => {}
        Err(error) => eprintln!("Retained Specialist root migration marker: {error}"),
    }
}

/// An open move: rolls back unless committed after the new `bots.json` is on disk.
/// `_lock` is released only after `commit` or `Drop::drop` has removed the marker, so the
/// service never finds an unmarked, half-moved state.
pub(super) struct Switch<'a> {
    data_root: &'a Path,
    target_root: String,
    created: Vec<String>,
    done: bool,
    _lock: AssetsLock,
}

impl Switch<'_> {
    /// Call after `bots.json` v3 is saved: keeps the copy and lifts the marker.
    pub(super) fn commit(mut self) {
        self.done = true;
        if let Err(error) = fs::remove_file(marker_path(self.data_root)) {
            // The marker stays and blocks until the next start verifies the committed file.
            eprintln!("Failed to remove {MIGRATION_FILE}: {error}");
        }
    }
}

impl Drop for Switch<'_> {
    /// Settles from what is on disk, as start-up recovery does: a save that reported an error
    /// after `bots.json` was already replaced keeps the copy it now points at, and an unreadable
    /// `bots.json` leaves the marker (and the copy) for the next start to verify.
    fn drop(&mut self) {
        if self.done {
            return;
        }
        match store::read_bots(self.data_root) {
            Ok(file) => {
                if !committed_to(&file, &self.target_root) {
                    remove_created(&self.target_root, &self.created);
                }
                let _ = fs::remove_file(marker_path(self.data_root));
            }
            Err(error) => eprintln!(
                "Retained Specialist root migration marker for verification at next startup: {}",
                error.message
            ),
        }
    }
}

fn conflict(message: impl Into<String>) -> StoreError {
    StoreError::conflict(message)
}

/// Check a chosen target root: an absolute, existing, empty plain folder reached through no link,
/// not too broad, and clear of the data root, the general memory root and every current home.
fn check_target(
    data_root: &Path,
    home: &Path,
    file: &BotsFile,
    raw: &str,
) -> Result<PathBuf, StoreError> {
    let bad = |message: String| StoreError::bad_request(message);
    if !crate::settings::valid_dir_syntax(raw) || !absolute(raw) {
        return Err(bad(text(
            "员工根目录必须是绝对路径，且不含 `.` 或 `..`",
            "The Specialist root must be an absolute path without `.` or `..` components",
        )
        .into()));
    }
    let target = PathBuf::from(raw);
    check_root_clear(data_root, home, &target, raw).map_err(bad)?;
    if !plain_dir(&target) {
        return Err(bad(text(
            "员工根目录必须是已存在、不经过符号链接的普通目录",
            "Choose an existing directory with no symlinks in its path for the Specialist root",
        )
        .into()));
    }
    check_no_escaping_symlinks(&target, home, &target).map_err(bad)?;
    if fs::read_dir(&target)
        .map_err(|err| {
            bad(format!(
                "{}{err}",
                text(
                    "无法读取目标目录：",
                    "Cannot read the destination directory: "
                )
            ))
        })?
        .next()
        .is_some()
    {
        return Err(bad(text(
            "目标目录非空，请选择空目录",
            "The destination is not empty. Choose an empty directory",
        )
        .into()));
    }
    let source = file.bots_root(home);
    if dirs_overlap(&target, &source) {
        return Err(bad(text(
            "目标目录不能与当前员工根目录相同或互相包含",
            "The destination must not overlap the current Specialist root",
        )
        .into()));
    }
    if file
        .bots
        .iter()
        .filter_map(|bot| bot.legacy_dir.as_deref())
        .any(|dir| Path::new(dir).is_absolute() && dirs_overlap(&target, Path::new(dir)))
    {
        return Err(bad(text(
            "目标目录不能与员工的旧目录相同或互相包含",
            "The destination must not overlap a previous Specialist directory",
        )
        .into()));
    }
    Ok(target)
}

/// What every specialist root must satisfy, chosen or already in use: not too broad and clear of
/// the data root and the general memory root (the service blocks such a root on every use).
fn check_root_clear(data_root: &Path, home: &Path, root: &Path, raw: &str) -> Result<(), String> {
    if crate::settings::too_broad_dir(raw, Some(home)) {
        return Err(
            text(
                "员工根目录范围过大：不能使用根目录、主目录、主目录的上级目录、盘符根或 UNC 根",
                "Choose a narrower Specialist root. You cannot use the filesystem root, your home directory or its ancestors, a drive root or a UNC root",
            ).into(),
        );
    }
    if dirs_overlap(root, data_root) {
        return Err(text(
            "员工根目录不能与 AgentNave 数据目录相同或互相包含",
            "The Specialist root must not overlap the AgentNave data directory",
        )
        .into());
    }
    if dirs_overlap(root, &crate::memory::effective_root(data_root, home)) {
        return Err(text(
            "员工根目录不能与通用记忆根相同或互相包含",
            "The Specialist root must not overlap the General memory root",
        )
        .into());
    }
    Ok(())
}

/// The service's check of a v3 root before any use, reads included: clear of the general memory
/// root, and not a link or reached through one.
pub(super) fn check_root_in_use(
    data_root: &Path,
    home: &Path,
    root: &Path,
) -> Result<(), StoreError> {
    if dirs_overlap(root, &crate::memory::effective_root(data_root, home)) {
        return Err(conflict(text(
            &format!(
                "员工根目录 {} 与通用记忆根相同或互相包含；请在托盘把两者分开",
                root.display()
            ),
            &format!(
                "The Specialist root {} overlaps the General memory root. Choose separate directories in the tray app",
                root.display()
            ),
        ).to_owned()));
    }
    check_no_escaping_symlinks(root, home, root).map_err(StoreError::bad_request)
}

/// Check the specialist root a v3 file already names before a Bot write lands in it.
pub(super) fn check_current_root(
    data_root: &Path,
    home: &Path,
    file: &BotsFile,
) -> Result<(), StoreError> {
    let root = file.bots_root(home);
    let raw = root.to_str().unwrap_or_default();
    check_root_clear(data_root, home, &root, raw).map_err(|err| {
        conflict(text(
            &format!(
                "{err}；请在托盘把员工根目录切换到合适的空目录"
            ),
            &format!(
                "{err}. Choose a suitable empty directory for the Specialist root in the tray app"
            ),
        ).to_owned())
    })
}

/// Whether `bot` lives inside `source`: either it has no explicit absolute `legacy_dir`, or its
/// `legacy_dir` names or overlaps `source` (including `<source>/<id>`).
fn bot_in_source(bot: &super::BotConfig, source: &Path) -> bool {
    let Some(raw) = bot.legacy_dir.as_deref() else {
        return true;
    };
    if !absolute(raw) {
        return true;
    }
    let dir = Path::new(raw);
    dirs_same(dir, &store::bot_home(source, &bot.id)) || dirs_overlap(dir, source)
}

/// Check the root being moved from. `Ok(true)`: a plain folder to copy. `Ok(false)`: absent,
/// allowed only when no employee lives in it. A link, a non-folder, an unreadable or missing
/// root that still holds employees stops the move, so no asset is left behind.
fn check_source(home: &Path, file: &BotsFile, source: &Path) -> Result<bool, StoreError> {
    let stop = |why: String| {
        conflict(text(
            &format!(
                "当前员工根目录 {} {why}，无法确认其中的员工资产；请恢复后重试，原配置未改动",
                source.display()
            ),
            &format!(
                "Cannot verify the Specialist assets in {}: {why}. Restore the directory and try again. Your settings are unchanged",
                source.display()
            ),
        ).to_owned())
    };
    match fs::symlink_metadata(source) {
        Ok(meta) if meta.is_dir() && store::plain_entry(&meta) => {
            check_no_escaping_symlinks(source, home, source).map_err(stop)?;
            Ok(true)
        }
        Ok(_) => Err(stop(
            text(
                "是符号链接或不是普通目录",
                "the path is a symlink or is not a regular directory",
            )
            .into(),
        )),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            match file.bots.iter().find(|bot| bot_in_source(bot, source)) {
                Some(bot) => Err(stop(
                    text(
                        &format!("不存在（可能未挂载），员工 `{}` 在其中", bot.id),
                        &format!(
                            "the directory for Specialist `{}` is missing or unmounted",
                            bot.id
                        ),
                    )
                    .to_owned(),
                )),
                None => Ok(false),
            }
        }
        Err(err) => Err(stop(
            text(
                &format!("无法读取（{err}）"),
                &format!("the directory cannot be read ({err})"),
            )
            .to_owned(),
        )),
    }
}

/// Check a target root without touching anything, so mistakes surface before writes pause.
pub(super) fn check_target_only(
    data_root: &Path,
    home: &Path,
    file: &BotsFile,
    raw: &str,
) -> Result<(), StoreError> {
    check_target(data_root, home, file, raw.trim()).map(|_| ())
}

/// Bring `file` to v3 on `target` (the current root when `None`): copy each legacy `dir` into
/// `<root>/<id>` and, when switching, the whole current root first. On success `file` is v3 and
/// the returned [`Switch`] must be committed after it is saved. Callers hold the store's write lock
/// inside a verified write-quiescence window.
pub(super) fn begin<'a>(
    data_root: &'a Path,
    home: &Path,
    file: &mut BotsFile,
    target: Option<&str>,
) -> Result<Switch<'a>, StoreError> {
    if let Err(error) = recover(data_root) {
        return Err(conflict(error));
    }
    let source = file.bots_root(home);
    let mut create_source = false;
    let (root, root_raw) = match target {
        Some(raw) => (check_target(data_root, home, file, raw.trim())?, raw.trim()),
        None => {
            let raw = source.to_str().ok_or_else(|| {
                StoreError::bad_request(text(
                    "员工根目录路径含无法保存的字符",
                    "The Specialist root path contains characters that cannot be saved",
                ))
            })?;
            check_root_clear(data_root, home, &source, raw).map_err(conflict)?;
            match fs::symlink_metadata(&source) {
                Ok(meta) if meta.is_dir() && store::plain_entry(&meta) => {}
                Err(ref err)
                    if err.kind() == std::io::ErrorKind::NotFound
                        && source == store::default_bots_root_in(home) =>
                {
                    create_source = true;
                }
                _ => {
                    return Err(conflict(
                        text(
                            &format!("员工根目录 {} 不存在或不是普通目录", source.display()),
                            &format!(
                                "The Specialist root {} is missing or is not a regular directory",
                                source.display()
                            ),
                        )
                        .to_owned(),
                    ));
                }
            }
            check_no_escaping_symlinks(&source, home, &source).map_err(StoreError::bad_request)?;
            (source.clone(), raw)
        }
    };
    let root_raw = root_raw.to_owned();
    let switching = target.is_some();
    let copy_source = switching && check_source(home, file, &source)?;

    // Plan first: every source and destination is checked before anything is written.
    let mut copies: Vec<(PathBuf, PathBuf)> = Vec::new();
    let mut created: Vec<String> = Vec::new();
    if copy_source {
        for entry in fs::read_dir(&source).map_err(|err| {
            conflict(format!(
                "{}{err}",
                text("无法读取员工根目录：", "Cannot read the Specialist root: ")
            ))
        })? {
            let entry = entry.map_err(|err| {
                conflict(format!(
                    "{}{err}",
                    text(
                        "读取员工根目录失败：",
                        "Failed to read the Specialist root: "
                    )
                ))
            })?;
            created.push(root.join(entry.file_name()).display().to_string());
        }
        copies.push((source.clone(), root.clone()));
    }
    for bot in &file.bots {
        let Some(dir) = bot.legacy_dir.as_deref().map(Path::new) else {
            continue;
        };
        // A relative `dir` was never used: the Bot already lives at `<root>/<id>`.
        if !dir.is_absolute() {
            continue;
        }
        let in_source = store::bot_home(&source, &bot.id);
        let dest = store::bot_home(&root, &bot.id);
        if !plain_dir(dir) {
            return Err(conflict(text(
                &format!(
                    "员工 `{}` 的旧目录 {} 不存在或不是普通目录；请恢复该目录后重试，原配置未改动",
                    bot.id,
                    dir.display()
                ),
                &format!(
                    "The previous directory for Specialist `{}` at {} is missing or is not a regular directory. Restore it and try again. Your settings are unchanged",
                    bot.id,
                    dir.display()
                ),
            ).to_owned()));
        }
        if (!switching || copy_source) && dirs_same(dir, &in_source) {
            continue;
        }
        if dirs_overlap(dir, &root) {
            return Err(conflict(text(
                &format!(
                    "员工 `{}` 的旧目录 {} 与员工根目录重叠，无法归并",
                    bot.id,
                    dir.display()
                ),
                &format!(
                    "Cannot merge the previous directory for Specialist `{}` at {} because it overlaps the Specialist root",
                    bot.id,
                    dir.display()
                ),
            ).to_owned()));
        }
        let occupied = if switching {
            fs::symlink_metadata(&in_source).is_ok()
        } else {
            fs::symlink_metadata(&dest).is_ok()
        };
        if occupied {
            return Err(conflict(text(
                &format!(
                    "员工 `{}` 的旧目录 {} 与员工根目录中已有的 `{}` 冲突；请先处理冲突，原配置未改动",
                    bot.id,
                    dir.display(),
                    bot.id
                ),
                &format!(
                    "The previous directory for Specialist `{}` at {} conflicts with `{}` in the Specialist root. Resolve the conflict first. Your settings are unchanged",
                    bot.id,
                    dir.display(),
                    bot.id
                ),
            ).to_owned()));
        }
        created.push(dest.display().to_string());
        copies.push((dir.to_path_buf(), dest));
    }

    let mut marker = Marker {
        version: MARKER_VERSION,
        from_version: file.version,
        source_root: source.display().to_string(),
        target_root: root_raw.clone(),
        created: created.clone(),
        pid: std::process::id(),
        started_ms: crate::update::guard::now_ms(),
    };
    let value =
        serde_json::to_value(&marker).map_err(|err| StoreError::internal(err.to_string()))?;
    // Marker first, then the shared lock: a service write either finished before we got the
    // lock or takes it afterwards and finds the marker.
    write_atomic(data_root, MIGRATION_FILE, &value).map_err(StoreError::internal)?;
    let lock = match AssetsLock::acquire(data_root, ASSETS_LOCK_WAIT) {
        Ok(lock) => lock,
        Err(err) => {
            let _ = fs::remove_file(marker_path(data_root));
            return Err(err);
        }
    };
    // Until copying starts a rollback has nothing of its own to remove.
    let mut switch = Switch {
        data_root,
        target_root: root_raw.clone(),
        created: Vec::new(),
        done: false,
        _lock: lock,
    };
    // Under the lock the file must still be the one this move was planned from.
    if store::read_bots(data_root).ok().as_ref() != Some(&*file) {
        return Err(conflict(text(
            "bots.json 在迁移准备期间被改动，本次未做任何改动；请重试",
            "bots.json changed while preparing the migration. No changes were made. Try again",
        )));
    }
    // The checks of the plan, again under the lock: the source may have been unmounted or swapped
    // for a link, and something may have appeared where this move writes.
    if switching {
        if check_source(home, file, &source)? != copy_source {
            return Err(conflict(text(
                "当前员工根目录在迁移准备期间发生变化，本次未做任何改动；请重试",
                "The Specialist root changed while preparing the migration. No changes were made. Try again",
            )));
        }
        if !plain_dir(&root)
            || fs::read_dir(&root).map_or(true, |mut entries| entries.next().is_some())
        {
            return Err(conflict(text(
                &format!(
                    "{} 在迁移准备期间被占用或已改变，本次未做任何改动；请重试",
                    root.display()
                ),
                &format!(
                    "{} was taken or changed while preparing the migration. No changes were made. Try again",
                    root.display()
                ),
            ).to_owned()));
        }
    }
    for (_, to) in &copies {
        if to != &root && fs::symlink_metadata(to).is_ok() {
            return Err(conflict(text(
                &format!(
                    "{} 在迁移准备期间被占用，本次未做任何改动；请重试",
                    to.display()
                ),
                &format!(
                    "{} was taken while preparing the migration. No changes were made. Try again",
                    to.display()
                ),
            ).to_owned()));
        }
    }
    // A write that finished just before the lock may have added a top-level entry: record it so
    // a rollback still removes everything this move creates.
    if copy_source {
        for entry in fs::read_dir(&source).map_err(|err| {
            conflict(format!(
                "{}{err}",
                text("无法读取员工根目录：", "Cannot read the Specialist root: ")
            ))
        })? {
            let entry = entry.map_err(|err| {
                conflict(format!(
                    "{}{err}",
                    text(
                        "读取员工根目录失败：",
                        "Failed to read the Specialist root: "
                    )
                ))
            })?;
            let dest = root.join(entry.file_name());
            if copies.iter().any(|(_, to)| to != &root && to == &dest) {
                return Err(conflict(text(
                    &format!(
                        "{} 在迁移准备期间出现同名目录冲突，本次未做任何改动；请重试",
                        dest.display()
                    ),
                    &format!(
                        "A directory with the same name appeared at {} while preparing the migration. No changes were made. Try again",
                        dest.display()
                    ),
                ).to_owned()));
            }
            let path = dest.display().to_string();
            if !created.contains(&path) {
                created.push(path);
            }
        }
        if created != marker.created {
            marker.created.clone_from(&created);
            let value = serde_json::to_value(&marker)
                .map_err(|err| StoreError::internal(err.to_string()))?;
            write_atomic(data_root, MIGRATION_FILE, &value).map_err(StoreError::internal)?;
        }
    }
    switch.created = created;

    if create_source {
        match fs::symlink_metadata(&root) {
            Err(ref err) if err.kind() == std::io::ErrorKind::NotFound => {
                create_private_dir(&root).map_err(|err| {
                    StoreError::internal(format!(
                        "{}{err}",
                        text(
                            "无法创建员工根目录：",
                            "Cannot create the Specialist root: "
                        )
                    ))
                })?;
            }
            Ok(meta) if meta.is_dir() && store::plain_entry(&meta) => {}
            _ => {
                return Err(conflict(text(
                    &format!(
                        "员工根目录 {} 在迁移准备期间发生变化，本次未做任何改动；请重试",
                        root.display()
                    ),
                    &format!(
                        "The Specialist root {} changed while preparing the migration. No changes were made. Try again",
                        root.display()
                    ),
                ).to_owned()));
            }
        }
    }

    for (from, to) in &copies {
        if to != &root {
            create_private_dir(to).map_err(|err| {
                StoreError::internal(
                    text(
                        &format!("无法创建 {}：{err}", to.display()),
                        &format!("Cannot create {}: {err}", to.display()),
                    )
                    .to_owned(),
                )
            })?;
        }
        copy_verified(from, to).map_err(|err| {
            conflict(
                text(
                    &format!("{err}；原目录与原配置保留"),
                    &format!("{err}. The original directory and settings were kept"),
                )
                .to_owned(),
            )
        })?;
    }

    file.version = BOTS_VERSION;
    file.root = Some(root_raw);
    for bot in &mut file.bots {
        bot.legacy_dir = None;
    }
    Ok(switch)
}

#[cfg(test)]
pub(crate) fn write_marker_for_test(
    data_root: &Path,
    source: &str,
    target: &str,
    created: &[&str],
    pid: u32,
) {
    let marker = Marker {
        version: MARKER_VERSION,
        from_version: 2,
        source_root: source.to_owned(),
        target_root: target.to_owned(),
        created: created.iter().map(|s| (*s).to_owned()).collect(),
        pid,
        started_ms: 0,
    };
    write_atomic(
        data_root,
        MIGRATION_FILE,
        &serde_json::to_value(marker).unwrap(),
    )
    .unwrap();
}
