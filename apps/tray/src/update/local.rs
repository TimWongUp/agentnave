//! The local installers (macOS and Windows) use the tray's embedded wheel and service layout
//! without starting the UI.
use super::*;

pub(crate) fn entry() {
    let mut args = std::env::args_os().skip(1);
    let Some(action) = args.next() else { return };
    let result = match action.to_str() {
        Some("--local-install-info") => {
            println!(
                "{}",
                json!({"install_version": INSTALL_VERSION, "dogfood": crate::DOGFOOD})
            );
            Ok(())
        }
        Some("--prepare-embedded-service" | "--activate-embedded-service") => args
            .next()
            .map(PathBuf::from)
            .filter(|path| path.is_absolute() && args.next().is_none())
            .ok_or_else(|| "需要提供应用数据目录的绝对路径".to_owned())
            .and_then(|app_data| local_service(&app_data, action == "--activate-embedded-service")),
        _ => return,
    };
    if let Err(error) = result {
        eprintln!("{error}");
        std::process::exit(1);
    }
    std::process::exit(0);
}

fn local_service(app_data: &Path, activate: bool) -> Result<(), String> {
    if crate::PREVIEW || !INSTALL_VERSION.contains('+') {
        return Err("本机安装需要带独立构建号的非预览版".into());
    }
    let dirs = slot_dirs(
        app_data,
        &ToolDirs {
            home: dirs::home_dir().ok_or("无法定位用户目录")?,
            tools: PathBuf::new(),
            bin: PathBuf::new(),
            network: std::env::vars().collect(),
        },
        INSTALL_VERSION,
    );
    let env = dirs.tools.join("agentnave");
    let bin = dirs.bin.join(if cfg!(windows) {
        "agentnave-mcp.exe"
    } else {
        "agentnave-mcp"
    });
    let ready = || {
        installed_version(&env).as_deref() == Some(INSTALL_VERSION)
            && crate::detect::executable(&bin)
    };
    let base = app_data.join("service");
    let marker = base.join(INSTALL_VERSION).join("gc-v1");
    let _staging_lease = if !activate && !ready() {
        // A subsequent installer must wait if the previous caller exited while uv was staging.
        let leases = base.join(".leases");
        fs::create_dir_all(&leases).map_err(|error| error.to_string())?;
        let lease = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(leases.join(format!("{INSTALL_VERSION}.lock")))
            .map_err(|error| error.to_string())?;
        lease.try_lock().map_err(|error| error.to_string())?;
        let active = fs::read_to_string(base.join("active.json"))
            .ok()
            .and_then(|raw| serde_json::from_str::<Value>(&raw).ok());
        if !ready() {
            if active.is_some_and(|value| value["version"].as_str() == Some(INSTALL_VERSION))
                || marker.exists()
            {
                return Err("已有服务槽位不完整，请先回滚或清理".into());
            }
            let uv = find_uv().ok_or("未找到 uv，请先安装 uv")?;
            install_service(&uv, &dirs)?;
        }
        Some(lease)
    } else {
        None
    };
    if !ready() {
        return Err("嵌入服务安装不完整".into());
    }
    cleanup::register(&env);
    if fs::read(marker).as_deref().ok() != Some(b"1") {
        return Err("无法登记服务槽位的运行租约".into());
    }
    if activate {
        activate_slot(app_data, INSTALL_VERSION, &dirs)?;
    }
    Ok(())
}
