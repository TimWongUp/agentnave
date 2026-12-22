use super::*;
#[cfg(unix)]
use std::process::{Command, Stdio};

/// `ping` stands in for the launcher a host keeps running: it is copied, then replaced.
#[cfg(windows)]
#[test]
fn a_running_launcher_is_replaced_and_its_old_copy_removed_later() {
    let temp = tempfile::tempdir().unwrap();
    let base = temp.path();
    let system = std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap()).join("System32");
    let (old, new) = (system.join("PING.EXE"), system.join("whoami.exe"));
    write(base, &old).unwrap();
    assert!(matches(base, &old) && !matches(base, &new));
    let fixed = base.join("bin/agentnave-mcp.exe");
    let mut running = std::process::Command::new(&fixed)
        .args(["-n", "60", "127.0.0.1"])
        .stdout(std::process::Stdio::null())
        .spawn()
        .unwrap();
    write(base, &new).unwrap();
    assert!(matches(base, &new));
    assert!(
        running.try_wait().unwrap().is_none(),
        "the host's process keeps running"
    );
    running.kill().unwrap();
    running.wait().unwrap();
    // The next call sweeps what the running copy kept in place.
    write(base, &new).unwrap();
    assert_eq!(fs::read_dir(base.join("bin")).unwrap().count(), 1);
    // A version without its launcher leaves the working one alone.
    assert!(write(base, &base.join("missing.exe")).is_err());
    assert!(matches(base, &new));
}

#[cfg(unix)]
#[test]
fn fixed_script_executes_versioned_target_and_preserves_arguments() {
    let temp = tempfile::tempdir().unwrap();
    let base = temp
        .path()
        .join("Application Support/it's AgentNave/service");
    let target = base.join("1.2.0/bin/agentnave-mcp");
    fs::create_dir_all(target.parent().unwrap()).unwrap();
    fs::write(&target, "#!/bin/sh\nprintf '%s\\n' \"$$\" \"$@\"\n").unwrap();
    fs::set_permissions(&target, fs::Permissions::from_mode(0o755)).unwrap();
    write(&base, &target).unwrap();
    let fixed = base.join("bin/agentnave-mcp");
    assert_eq!(
        fs::metadata(&fixed).unwrap().permissions().mode() & 0o777,
        0o755
    );
    let child = Command::new(&fixed)
        .args(["two words", "'quoted'", "$(literal)"])
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let pid = child.id().to_string();
    let output = child.wait_with_output().unwrap();
    assert!(output.status.success());
    assert_eq!(
        String::from_utf8(output.stdout)
            .unwrap()
            .lines()
            .collect::<Vec<_>>(),
        [pid.as_str(), "two words", "'quoted'", "$(literal)"]
    );
    let new = base.join("1.3.0/bin/agentnave-mcp");
    write(&base, &new).unwrap();
    assert!(
        fs::read_to_string(&fixed)
            .unwrap()
            .contains("1.3.0/bin/agentnave-mcp")
    );
    assert_eq!(fs::read_dir(fixed.parent().unwrap()).unwrap().count(), 1);
}

#[cfg(unix)]
#[test]
fn failed_manifest_swap_restores_the_previous_fixed_script() {
    let temp = tempfile::tempdir().unwrap();
    let base = temp.path();
    write(base, Path::new("/old/bin/agentnave-mcp")).unwrap();
    let before = fs::read(base.join("bin/agentnave-mcp")).unwrap();
    fs::create_dir(base.join("active.json")).unwrap();
    let result = crate::update::write_active_manifest(
        base,
        &serde_json::json!({"version":"new","bin":"/new/bin/agentnave-mcp"}),
    );
    assert!(result.is_err());
    assert_eq!(fs::read(base.join("bin/agentnave-mcp")).unwrap(), before);
    assert_eq!(fs::read_dir(base).unwrap().count(), 2);
}
