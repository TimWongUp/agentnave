//! Native folder and `SKILL.md` file pickers dedicated to specialist skill selection.
//!
//! Kept isolated from `video_packs::picker` so video pack behavior stays untouched:
//! - macOS reuses `video_packs::picker::choose` for library folders and uses `NSOpenPanel` for
//!   selecting `SKILL.md` files inside the chosen library.
//! - Windows uses the existing `windows` crate's native `IFileOpenDialog` on a dedicated STA
//!   thread (no extra crate dependencies, no desktop scripting).

#[cfg(not(any(target_os = "macos", windows)))]
use crate::preferences::general::text;
use std::path::{Path, PathBuf};

/// Strip Windows verbatim path prefixes (`\\?\C:\...` -> `C:\...`, `\\?\UNC\...` -> `\\...`)
/// so shell dialogs and persisted skill paths stay normal and readable.
pub(crate) fn strip_verbatim_prefix(raw: &str) -> String {
    if let Some(unc) = raw.strip_prefix(r"\\?\UNC\") {
        format!(r"\\{unc}")
    } else if let Some(rest) = raw.strip_prefix(r"\\?\") {
        rest.to_owned()
    } else {
        raw.to_owned()
    }
}

#[cfg(target_os = "macos")]
unsafe fn url_to_pathbuf(url: *mut objc2::runtime::AnyObject) -> Option<PathBuf> {
    use objc2::{msg_send, runtime::AnyObject};
    if url.is_null() {
        return None;
    }
    let path: *mut AnyObject = unsafe { msg_send![url, path] };
    if path.is_null() {
        return None;
    }
    let utf8: *const std::ffi::c_char = unsafe { msg_send![path, UTF8String] };
    if utf8.is_null() {
        None
    } else {
        Some(PathBuf::from(
            unsafe { std::ffi::CStr::from_ptr(utf8) }
                .to_string_lossy()
                .into_owned(),
        ))
    }
}

#[cfg(target_os = "macos")]
pub(crate) fn choose_skill_root(app: &tauri::AppHandle) -> Result<Option<PathBuf>, String> {
    crate::video_packs::picker::choose(app, false)
}

#[cfg(target_os = "macos")]
pub(crate) fn choose_skill_files(
    app: &tauri::AppHandle,
    initial_dir: Option<&Path>,
    multiple: bool,
) -> Result<Vec<PathBuf>, String> {
    let initial = initial_dir.and_then(|dir| dir.to_str().map(str::to_owned));
    let (sender, receiver) = std::sync::mpsc::channel();
    app.run_on_main_thread(move || {
        let chosen = unsafe {
            use objc2::{
                msg_send,
                runtime::{AnyClass, AnyObject, Bool},
            };
            let class = AnyClass::get(c"NSOpenPanel").expect("AppKit provides NSOpenPanel");
            let panel: *mut AnyObject = msg_send![class, openPanel];
            let _: () = msg_send![panel, setCanChooseFiles: Bool::YES];
            let _: () = msg_send![panel, setCanChooseDirectories: Bool::NO];
            let _: () = msg_send![panel, setAllowsMultipleSelection: Bool::new(multiple)];
            let _: () = msg_send![panel, setCanCreateDirectories: Bool::NO];
            if let Some(dir_str) = initial.as_deref()
                && let Some(nsurl_cls) = AnyClass::get(c"NSURL")
            {
                let ns_path = objc2_foundation::NSString::from_str(dir_str);
                let dir_url: *mut AnyObject = msg_send![nsurl_cls, fileURLWithPath: &*ns_path];
                if !dir_url.is_null() {
                    let _: () = msg_send![panel, setDirectoryURL: dir_url];
                }
            }
            let result: isize = msg_send![panel, runModal];
            let mut out = Vec::new();
            if result == 1 {
                let urls: *mut AnyObject = msg_send![panel, URLs];
                if !urls.is_null() {
                    let count: usize = msg_send![urls, count];
                    for idx in 0..count {
                        let url: *mut AnyObject = msg_send![urls, objectAtIndex: idx];
                        if let Some(path) = url_to_pathbuf(url) {
                            out.push(path);
                        }
                    }
                }
            }
            out
        };
        let _ = sender.send(chosen);
    })
    .map_err(|error| error.to_string())?;
    receiver.recv().map_err(|error| error.to_string())
}

#[cfg(windows)]
mod win {
    use super::strip_verbatim_prefix;
    use crate::preferences::general::text;
    use std::path::{Path, PathBuf};
    use windows::Win32::Foundation::{ERROR_CANCELLED, RPC_E_CHANGED_MODE, S_FALSE, S_OK};
    use windows::Win32::System::Com::{
        CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE, CoCreateInstance,
        CoInitializeEx, CoTaskMemFree, CoUninitialize,
    };
    use windows::Win32::UI::Shell::Common::COMDLG_FILTERSPEC;
    use windows::Win32::UI::Shell::{
        FOS_ALLOWMULTISELECT, FOS_FILEMUSTEXIST, FOS_FORCEFILESYSTEM, FOS_PATHMUSTEXIST,
        FOS_PICKFOLDERS, FileOpenDialog, IFileOpenDialog, IShellItem, SHCreateItemFromParsingName,
        SIGDN_FILESYSPATH,
    };
    use windows::core::{HRESULT, HSTRING, PCWSTR};

    struct ComGuard(bool);

    impl Drop for ComGuard {
        fn drop(&mut self) {
            if self.0 {
                unsafe { CoUninitialize() };
            }
        }
    }

    fn init_sta() -> Result<ComGuard, String> {
        let hr = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) };
        if hr == S_OK || hr == S_FALSE {
            Ok(ComGuard(true))
        } else if hr == RPC_E_CHANGED_MODE {
            Ok(ComGuard(false))
        } else {
            Err(format!(
                "{}0x{:08X}",
                text(
                    "无法初始化 Windows 文件对话框 COM 环境：",
                    "Failed to initialize COM for the Windows file dialog: "
                ),
                hr.0 as u32
            ))
        }
    }

    fn is_cancelled(err: &windows::core::Error) -> bool {
        err.code() == HRESULT::from_win32(ERROR_CANCELLED.0)
    }

    unsafe fn shell_item_path(item: &IShellItem) -> Result<PathBuf, String> {
        let raw = unsafe { item.GetDisplayName(SIGDN_FILESYSPATH) }.map_err(|err| {
            format!(
                "{}{err}",
                text("无法读取所选路径：", "Cannot read the selected path: ")
            )
        })?;
        let text = unsafe { raw.to_string() }
            .map_err(|err| format!("{}{err}", text("路径编码无效：", "Invalid path encoding: ")));
        unsafe { CoTaskMemFree(Some(raw.0 as _)) };
        text.map(|s| PathBuf::from(strip_verbatim_prefix(&s)))
    }

    pub(super) fn pick_folder() -> Result<Option<PathBuf>, String> {
        let handle = std::thread::spawn(|| -> Result<Option<PathBuf>, String> {
            let _com = init_sta()?;
            unsafe {
                let dialog: IFileOpenDialog =
                    CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER).map_err(
                        |err| {
                            format!(
                                "{}{err}",
                                text("无法打开文件夹选择器：", "Cannot open the folder picker: ")
                            )
                        },
                    )?;
                let opts = dialog.GetOptions().map_err(|err| {
                    format!(
                        "{}{err}",
                        text(
                            "无法读取文件夹选择器选项：",
                            "Cannot read folder picker options: "
                        )
                    )
                })?;
                dialog
                    .SetOptions(opts | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST)
                    .map_err(|err| {
                        format!(
                            "{}{err}",
                            text(
                                "无法配置文件夹选择器：",
                                "Cannot configure the folder picker: "
                            )
                        )
                    })?;
                if let Err(err) = dialog.Show(None) {
                    if is_cancelled(&err) {
                        return Ok(None);
                    }
                    return Err(format!(
                        "{}{err}",
                        text(
                            "打开文件夹选择器失败：",
                            "Failed to open the folder picker: "
                        )
                    ));
                }
                let item = dialog.GetResult().map_err(|err| {
                    format!(
                        "{}{err}",
                        text("无法获取所选文件夹：", "Cannot get the selected folder: ")
                    )
                })?;
                shell_item_path(&item).map(Some)
            }
        });
        handle.join().map_err(|_| {
            text(
                "Windows 文件夹选择器线程异常结束",
                "The Windows folder picker thread exited unexpectedly",
            )
            .to_owned()
        })?
    }

    pub(super) fn pick_files(
        initial_dir: Option<&Path>,
        multiple: bool,
    ) -> Result<Vec<PathBuf>, String> {
        let initial = initial_dir.and_then(|dir| dir.to_str().map(strip_verbatim_prefix));
        let handle = std::thread::spawn(move || -> Result<Vec<PathBuf>, String> {
            let _com = init_sta()?;
            unsafe {
                let dialog: IFileOpenDialog =
                    CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER).map_err(
                        |err| {
                            format!(
                                "{}{err}",
                                text("无法打开文件选择器：", "Cannot open the file picker: ")
                            )
                        },
                    )?;
                let mut opts = dialog.GetOptions().map_err(|err| {
                    format!(
                        "{}{err}",
                        text(
                            "无法读取文件选择器选项：",
                            "Cannot read file picker options: "
                        )
                    )
                })? | FOS_FORCEFILESYSTEM
                    | FOS_PATHMUSTEXIST
                    | FOS_FILEMUSTEXIST;
                if multiple {
                    opts |= FOS_ALLOWMULTISELECT;
                }
                dialog.SetOptions(opts).map_err(|err| {
                    format!(
                        "{}{err}",
                        text("无法配置文件选择器：", "Cannot configure the file picker: ")
                    )
                })?;

                let skill_name = HSTRING::from("SKILL.md");
                let skill_spec = HSTRING::from("SKILL.md");
                let md_name = HSTRING::from("Markdown (*.md)");
                let md_spec = HSTRING::from("*.md");
                let filters = [
                    COMDLG_FILTERSPEC {
                        pszName: PCWSTR(skill_name.as_ptr()),
                        pszSpec: PCWSTR(skill_spec.as_ptr()),
                    },
                    COMDLG_FILTERSPEC {
                        pszName: PCWSTR(md_name.as_ptr()),
                        pszSpec: PCWSTR(md_spec.as_ptr()),
                    },
                ];
                let _ = dialog.SetFileTypes(&filters);

                if let Some(dir_str) = initial.as_deref() {
                    let dir_wide = HSTRING::from(dir_str);
                    if let Ok(folder) =
                        SHCreateItemFromParsingName::<_, _, IShellItem>(&dir_wide, None)
                    {
                        let _ = dialog.SetFolder(&folder);
                    }
                }

                if let Err(err) = dialog.Show(None) {
                    if is_cancelled(&err) {
                        return Ok(Vec::new());
                    }
                    return Err(format!(
                        "{}{err}",
                        text("打开文件选择器失败：", "Failed to open the file picker: ")
                    ));
                }

                let results = dialog.GetResults().map_err(|err| {
                    format!(
                        "{}{err}",
                        text("无法获取所选文件：", "Cannot get the selected file: ")
                    )
                })?;
                let count = results.GetCount().map_err(|err| {
                    format!(
                        "{}{err}",
                        text("无法统计所选文件数：", "Cannot count the selected files: ")
                    )
                })?;
                let mut out = Vec::with_capacity(count as usize);
                for idx in 0..count {
                    let item = results.GetItemAt(idx).map_err(|err| {
                        text(
                            &format!("无法读取第 {} 个所选文件：{err}", idx + 1),
                            &format!("Cannot read selected file number {}: {err}", idx + 1),
                        )
                        .to_owned()
                    })?;
                    out.push(shell_item_path(&item)?);
                }
                Ok(out)
            }
        });
        handle.join().map_err(|_| {
            text(
                "Windows 文件选择器线程异常结束",
                "The Windows file picker thread exited unexpectedly",
            )
            .to_owned()
        })?
    }
}

#[cfg(windows)]
pub(crate) fn choose_skill_root(_app: &tauri::AppHandle) -> Result<Option<PathBuf>, String> {
    win::pick_folder()
}

#[cfg(windows)]
pub(crate) fn choose_skill_files(
    _app: &tauri::AppHandle,
    initial_dir: Option<&Path>,
    multiple: bool,
) -> Result<Vec<PathBuf>, String> {
    win::pick_files(initial_dir, multiple)
}

#[cfg(not(any(target_os = "macos", windows)))]
pub(crate) fn choose_skill_root(_app: &tauri::AppHandle) -> Result<Option<PathBuf>, String> {
    Err(text(
        "此平台暂不支持选择技能库文件夹",
        "Selecting a Skill library folder is unavailable on this platform",
    )
    .into())
}

#[cfg(not(any(target_os = "macos", windows)))]
pub(crate) fn choose_skill_files(
    _app: &tauri::AppHandle,
    _initial_dir: Option<&Path>,
    _multiple: bool,
) -> Result<Vec<PathBuf>, String> {
    Err(text(
        "此平台暂不支持选择技能文件",
        "Selecting Skill files is unavailable on this platform",
    )
    .into())
}
