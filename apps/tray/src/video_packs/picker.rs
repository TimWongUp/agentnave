use std::path::{Path, PathBuf};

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
/// Asks for a folder. `can_create` lets the user make a new one in the panel, which only a
/// folder that is to hold new work (a project) wants.
pub(crate) fn choose(app: &tauri::AppHandle, can_create: bool) -> Result<Option<PathBuf>, String> {
    let (sender, receiver) = std::sync::mpsc::channel();
    app.run_on_main_thread(move || {
        // AppKit's modal panel and all borrowed Objective-C objects stay on the main thread.
        let chosen = unsafe {
            use objc2::{
                msg_send,
                runtime::{AnyClass, AnyObject, Bool},
            };
            let class = AnyClass::get(c"NSOpenPanel").expect("AppKit provides NSOpenPanel");
            let panel: *mut AnyObject = msg_send![class, openPanel];
            let _: () = msg_send![panel, setCanChooseFiles: Bool::NO];
            let _: () = msg_send![panel, setCanChooseDirectories: Bool::YES];
            let _: () = msg_send![panel, setAllowsMultipleSelection: Bool::NO];
            let _: () = msg_send![panel, setCanCreateDirectories: Bool::new(can_create)];
            let result: isize = msg_send![panel, runModal];
            if result == 1 {
                let url: *mut AnyObject = msg_send![panel, URL];
                url_to_pathbuf(url)
            } else {
                None
            }
        };
        let _ = sender.send(chosen);
    })
    .map_err(|error| error.to_string())?;
    receiver.recv().map_err(|error| error.to_string())
}

#[cfg(target_os = "macos")]
/// Asks for one or more existing files, optionally starting inside `initial_dir`.
pub(crate) fn choose_files(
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

#[cfg(not(target_os = "macos"))]
pub(crate) fn choose(
    _app: &tauri::AppHandle,
    _can_create: bool,
) -> Result<Option<PathBuf>, String> {
    Err("此平台暂不支持选择文件夹".into())
}

#[cfg(not(target_os = "macos"))]
pub(crate) fn choose_files(
    _app: &tauri::AppHandle,
    _initial_dir: Option<&Path>,
    _multiple: bool,
) -> Result<Vec<PathBuf>, String> {
    Err("此平台暂不支持选择文件".into())
}
