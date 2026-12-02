"""macOS local installation transaction. Invoke via install_local.sh."""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import filecmp
import json
import os
import plistlib
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypedDict, cast

APP_ID = "io.github.timwongup.agentnave"
APP_PATH = Path("/Applications/AgentNave.app")
ROOT = Path(__file__).resolve().parent.parent
LIVE_FRESH = 10
RECEIPT_FRESH = 20
SCHEMA_FILES = (
    "src/agentnave/db.py",
    "src/agentnave/schema.sql",
    "src/agentnave/retention-candidate.sql",
    "src/agentnave/isolated/store.py",
    "src/agentnave/collab/mail_db.py",
    "apps/tray/src/db.rs",
    "apps/tray/src/manage/mail.rs",
)
TRANSIENT = {"locks", "live", "connections", "account-slots"}
LOCAL_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\+[a-z0-9]+(?:\.[a-z0-9]+)*")
SERVICE_FILES = ("active.json", "bin/agentnave-mcp", "install-history.json")
CONTROL_FILES = ("dogfood.json", "local-install/current.json")


class InstallError(Exception):
    """An unsafe or incomplete switch."""


class Build(TypedDict):
    commit: str
    install_version: str
    dogfood: str | None
    started_at: str


class Recovery(TypedDict):
    directory: str
    phase: Literal["switching", "installed", "rolling-back"]
    before_version: str | None
    target: Build
    had_app: bool
    data_root: str
    schema_changes: list[str]


@dataclass(frozen=True)
class Layout:
    repo: Path
    app: Path
    app_id: str
    app_data: Path
    data: Path
    default_data: Path

    @classmethod
    def from_env(cls) -> Layout:
        app_path = Path(os.environ.get("AGENTNAVE_LOCAL_APP_PATH") or APP_PATH)
        if app_path.is_symlink():
            raise InstallError(f"目标 App 是符号链接：{app_path}")
        app = app_path.resolve()
        app_id = os.environ.get("AGENTNAVE_LOCAL_APP_ID") or APP_ID
        home = Path.home().resolve()
        default_data = home / ".agentnave"
        data = Path(os.environ.get("AGENTNAVE_DATA_DIR") or default_data).resolve()
        app_data = home / "Library/Application Support" / app_id
        if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", app_id):
            raise InstallError("应用标识无效")
        if same_path(app, APP_PATH.resolve()) != (app_id == APP_ID) or app.suffix != ".app":
            raise InstallError("使用自定义 App 路径时须同时设置不同的 AGENTNAVE_LOCAL_APP_ID")
        if data == app_data or data in app_data.parents or app_data in data.parents:
            raise InstallError("Studio 数据目录与应用支持目录必须分开")
        return cls(ROOT, app, app_id, app_data, data, default_data.resolve())

    @property
    def service(self) -> Path:
        return self.app_data / "service"

    @property
    def control(self) -> Path:
        return self.app_data / "local-install"

    @property
    def journal(self) -> Path:
        return self.control / "rollback.json"


def run(
    *args: str | Path,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> None:
    # All production subprocesses use explicit argv, including paths with spaces and quotes.
    subprocess.run(args, check=True, cwd=cwd, env=env)


def same_path(first: Path, second: Path) -> bool:
    return first == second or (first.exists() and second.exists() and first.samefile(second))


def git(layout: Layout, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("git", "-C", str(layout.repo), *args), capture_output=True, text=True, check=check
    )


def json_file(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise InstallError(f"状态文件无效：{path}")
    return cast(dict[str, object], value)


def replace_file(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        staging = Path(file.name)
        try:
            file.write(data)
            os.fchmod(file.fileno(), mode)
            file.flush()
            os.fsync(file.fileno())
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)


def write_json(path: Path, value: object) -> None:
    replace_file(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


@contextmanager
def transaction_lock(layout: Layout) -> Generator[None]:
    layout.control.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (layout.control / "install.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise InstallError("已有本机安装操作在运行") from exc
        yield


def active_version(layout: Layout) -> str | None:
    version = json_file(layout.service / "active.json").get("version")
    return version if isinstance(version, str) else None


def recovery(layout: Layout) -> Recovery | None:
    record = json_file(layout.journal)
    if not record:
        return None
    directory = record.get("directory")
    if not isinstance(directory, str) or not re.fullmatch(r"backup-[a-z0-9_]+", directory):
        raise InstallError(f"恢复记录中的备份目录无效：{layout.journal}")
    if (
        record.get("phase") not in ("switching", "installed", "rolling-back")
        or not isinstance(record.get("data_root"), str)
        or not isinstance(record.get("had_app"), bool)
        or not isinstance(record.get("target"), dict)
        or not isinstance(record.get("schema_changes"), list)
    ):
        raise InstallError(f"恢复记录无效：{layout.journal}")
    return cast(Recovery, record)


def processes() -> dict[int, tuple[int, str]]:
    rows = subprocess.check_output(("/bin/ps", "-axww", "-o", "pid=,ppid=,comm="), text=True)
    return {
        int(pid): (int(parent), command)
        for row in rows.splitlines()
        if len(fields := row.split(maxsplit=2)) == 3
        for pid, parent, command in (fields,)
    }


def refuse_tray_terminal() -> None:
    table = processes()
    pid = os.getppid()
    while pid > 1 and pid in table:
        pid, command = table[pid]
        if Path(command).name == "agentnave-tray":
            raise InstallError("请在独立终端运行，切换 App 会关闭托盘内嵌终端")
    if os.environ.get("AGENTNAVE_TRAY_TERMINAL"):
        raise InstallError("请在独立终端运行，切换 App 会关闭托盘内嵌终端")


def fresh_files(directory: Path, seconds: int) -> Iterator[Path]:
    now = time.time()
    try:
        paths = sorted(directory.iterdir())
    except FileNotFoundError:
        return
    for path in paths:
        with suppress(FileNotFoundError):
            if path.suffix == ".json" and abs(now - path.lstat().st_mtime) <= seconds:
                yield path


def refuse_live_work(layout: Layout) -> None:
    # The server only publishes a live view while work runs. A fresh but unreadable view fails closed.
    fresh = list(fresh_files(layout.data / "live", LIVE_FRESH))
    if fresh:
        raise InstallError("还有正在运行的任务，请等任务结束：" + "，".join(p.name for p in fresh))


def reconnect_hosts(layout: Layout) -> list[str]:
    active = active_version(layout)
    if active is None:
        return []
    hosts: set[str] = set()
    live_pids = processes()
    for path in fresh_files(layout.data / "connections", RECEIPT_FRESH):
        if path.is_symlink():
            continue
        with suppress(OSError, ValueError, InstallError):
            pid = re.fullmatch(r"([0-9]+)-[a-fA-F0-9]{32}", path.stem)
            if path.stat().st_size > 16_384 or (pid and int(pid[1]) not in live_pids):
                continue
            receipt = json_file(path)
            host = receipt.get("host_app") or receipt.get("host")
            if (
                isinstance(host, str)
                and receipt.get("version") == 1
                and "ended_ms" not in receipt
                and receipt.get("dispatched") is not True
                and receipt.get("runtime_version") != active
            ):
                hosts.add(host)
    return sorted(hosts)


def bundle_info(path: Path) -> dict[str, object]:
    with (path / "Contents/Info.plist").open("rb") as file:
        value = plistlib.load(file)
    if not isinstance(value, dict):
        raise InstallError(f"应用描述无效：{path}")
    return cast(dict[str, object], value)


def resolve_commit(layout: Layout, ref: str) -> str:
    return git(
        layout, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"
    ).stdout.strip()


def schema_check(layout: Layout, commit: str, main: str) -> list[str]:
    current = json_file(layout.control / "current.json")
    previous = current.get("commit")
    active = active_version(layout)
    if not isinstance(previous, str) or current.get("install_version") != active:
        # A release installed outside this script may still identify its commit via a release tag.
        version = (
            bundle_info(layout.app).get("CFBundleShortVersionString")
            if layout.app.exists()
            else None
        )
        tag = git(layout, "rev-parse", "--verify", f"refs/tags/v{version}^{{commit}}", check=False)
        previous = tag.stdout.strip() if tag.returncode == 0 else main
    changes = git(
        layout, "diff", "--name-only", previous, commit, "--", *SCHEMA_FILES
    ).stdout.splitlines()
    if changes and same_path(layout.data, layout.default_data):
        raise InstallError(
            "SQLite schema 相关文件有变化："
            + "，".join(changes)
            + "。请用 sqlite3 .backup 制作副本，设置 AGENTNAVE_DATA_DIR 为副本后演练。"
        )
    return changes


def plan(layout: Layout, ref: str) -> tuple[str, list[str]]:
    refuse_tray_terminal()
    refuse_live_work(layout)
    record = recovery(layout)
    if record and record["phase"] != "installed":
        raise InstallError("上次切换未完成，请先运行 rollback")
    if record:
        check_data_root(layout, record)
    commit = resolve_commit(layout, ref)
    main = resolve_commit(layout, "origin/main")
    if git(layout, "merge-base", "--is-ancestor", commit, main, check=False).returncode:
        raise InstallError("当前规则未开放未合并分支试跑，仅接受已合入 origin/main 的提交")
    if git(
        layout, "cat-file", "-e", f"{commit}:apps/tray/src/update/local.rs", check=False
    ).returncode:
        raise InstallError(
            "此提交尚未包含本机安装入口，请指定已合入 origin/main 且包含该入口的提交"
        )
    if layout.app.exists() and bundle_info(layout.app).get("CFBundleIdentifier") != layout.app_id:
        raise InstallError(f"目标路径已有其他应用：{layout.app}")
    if layout.app.is_symlink():
        raise InstallError(f"目标 App 是符号链接：{layout.app}")
    return commit, schema_check(layout, commit, main)


def copy_database(source: Path, target: Path) -> None:
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        subprocess.run(
            ("/usr/bin/sqlite3", "-readonly", "-cmd", ".timeout 5000", source, ".backup copy.db"),
            cwd=staging,
            check=True,
        )
        os.replace(Path(staging) / "copy.db", target)


def raise_walk_error(error: OSError) -> None:
    raise error


def saved_files(root: Path) -> Iterator[Path]:
    if not root.exists():
        return
    for directory, entries, files in root.walk(on_error=raise_walk_error):
        entries[:] = [
            name
            for name in entries
            if not (Path(directory) == root and name in TRANSIENT)
            and not (Path(directory) / name).is_symlink()
        ]
        for name in files:
            source = Path(directory) / name
            if name.endswith((".db-wal", ".db-shm", ".db-journal")) or source.is_symlink():
                continue
            if source.is_file():
                yield source


def snapshot_data(root: Path, target: Path) -> None:
    target.mkdir(mode=0o700)
    for source in saved_files(root):
        destination = target / source.relative_to(root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix == ".db":
            copy_database(source, destination)
        else:
            shutil.copy2(source, destination)


def data_changes(root: Path, backup: Path) -> list[str]:
    with tempfile.TemporaryDirectory() as directory:
        current = Path(directory) / "current"
        snapshot_data(root, current)
        current_paths = {p.relative_to(current) for p in saved_files(current)}
        backup_paths = {p.relative_to(backup) for p in saved_files(backup)}
        return sorted(
            path.as_posix()
            for path in current_paths | backup_paths
            if path not in current_paths
            or path not in backup_paths
            or not filecmp.cmp(current / path, backup / path, shallow=False)
        )


def copy_bundle(source: Path, target: Path) -> None:
    run("/usr/bin/ditto", source, target)


def switch_bundle(staged: Path, installed: Path) -> None:
    if not installed.exists():
        os.replace(staged, installed)
        return
    # Atomic exchange on the containing volume, even if both bundles are nonempty.
    swap = ctypes.CDLL(None, use_errno=True).renamex_np
    swap.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    swap.restype = ctypes.c_int
    if swap(os.fsencode(staged), os.fsencode(installed), 0x00000002):  # RENAME_SWAP
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(installed))


def stop_app(layout: Layout) -> bool:
    binary = str(layout.app / "Contents/MacOS/agentnave-tray")
    stopped = False
    for pid, (_, command) in processes().items():
        if command == binary:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
                stopped = True
    deadline = time.monotonic() + 10
    while any(command == binary for _, command in processes().values()):
        if time.monotonic() >= deadline:
            raise InstallError("AgentNave 未退出，请从菜单栏退出后重试")
        time.sleep(0.15)
    return stopped


def open_app(layout: Layout) -> None:
    if layout.app.exists():
        run(
            "/bin/sh",
            layout.repo / "scripts/open_tray.sh",
            "--env",
            f"HOME={Path.home()}",
            "--env",
            f"AGENTNAVE_DATA_DIR={layout.data}",
            layout.app,
        )


def build_app(layout: Layout, commit: str, dogfood: str | None, workspace: Path) -> Path:
    archive = workspace / "source.tar"
    run("git", "-C", layout.repo, "archive", "-o", archive, commit)
    source = workspace / "source"
    with tarfile.open(archive) as tar:
        tar.extractall(source, filter="data")
    tray = source / "apps/tray"
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("AGENTNAVE_PREVIEW", "AGENTNAVE_DOGFOOD", "TAURI_CONFIG")
        and not key.startswith(("TAURI_SIGNING_", "APPLE_"))
    }
    env["AGENTNAVE_BUILD_ID"] = f"t{commit}"
    target = workspace / "target"
    env["CARGO_TARGET_DIR"] = str(target)
    if dogfood:
        env["AGENTNAVE_DOGFOOD"] = dogfood
    run(
        "npx",
        "--yes",
        "@tauri-apps/cli@2.12.3",
        "build",
        "--ci",
        "--bundles",
        "app",
        "--config",
        json.dumps({"identifier": layout.app_id}),
        cwd=tray,
        env=env,
    )
    app = target / "release/bundle/macos/AgentNave.app"
    if bundle_info(app).get("CFBundleIdentifier") != layout.app_id:
        raise InstallError(f"构建产物的应用标识与安装目标不一致：{app}")
    return app


def build_info(app: Path, commit: str, dogfood: str | None) -> Build:
    binary = app / "Contents/MacOS/agentnave-tray"
    raw = json.loads(subprocess.check_output((binary, "--local-install-info")))
    version = raw["install_version"]
    if (
        not isinstance(version, str)
        or not LOCAL_VERSION.fullmatch(version)
        or not version.endswith(f"+t{commit}")
        or raw["dogfood"] != dogfood
    ):
        raise InstallError("构建产物的版本或试跑标识与目标提交不匹配")
    return {
        "commit": commit,
        "install_version": version,
        "dogfood": dogfood,
        "started_at": datetime.now(UTC).isoformat(),
    }


def backup_switch(layout: Layout, backup: Path, build: Build, schema: list[str]) -> Recovery:
    had_app = layout.app.exists()
    if had_app:
        copy_bundle(layout.app, backup / "AgentNave.app")
    for name in (*CONTROL_FILES, *(f"service/{name}" for name in SERVICE_FILES)):
        source = layout.app_data / name
        if source.is_file():
            destination = backup / "control" / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    snapshot_data(layout.data, backup / "data")
    return {
        "directory": backup.name,
        "before_version": active_version(layout),
        "phase": "switching",
        "target": build,
        "had_app": had_app,
        "data_root": str(layout.data),
        "schema_changes": schema,
    }


def install(layout: Layout, ref: str, dogfood: bool, dry_run: bool) -> None:
    if dry_run:
        commit, schema = plan(layout, ref)
        print(
            json.dumps(
                {
                    "commit": commit,
                    "build_id": f"t{commit}",
                    "dogfood": f"{ref}@{commit[:7]}" if dogfood else None,
                    "schema_changes": schema,
                },
                ensure_ascii=False,
            )
        )
        return
    refuse_tray_terminal()
    with transaction_lock(layout), tempfile.TemporaryDirectory() as workspace:
        commit, _ = plan(layout, ref)
        label = f"{ref}@{commit[:7]}" if dogfood else None
        app = build_app(layout, commit, label, Path(workspace))
        build = build_info(app, commit, label)
        run(app / "Contents/MacOS/agentnave-tray", "--prepare-embedded-service", layout.app_data)
        layout.app.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".agentnave-", dir=layout.app.parent) as staging:
            candidate = Path(staging) / layout.app.name
            copy_bundle(app, candidate)
            _, schema = plan(layout, commit)
            prepare_switch(layout, candidate, build, schema)
    show_status(layout)


def prepare_switch(layout: Layout, candidate: Path, build: Build, schema: list[str]) -> None:
    backup = Path(tempfile.mkdtemp(prefix="backup-", dir=layout.control))
    stopped = False
    try:
        stopped = stop_app(layout)
        refuse_live_work(layout)
        record = backup_switch(layout, backup, build, schema)
        write_json(layout.journal, record)
    except BaseException:
        # An interrupt just after publication must leave the published recovery point intact.
        published = recovery(layout)
        if not published or published["directory"] != backup.name:
            shutil.rmtree(backup)
            if stopped:
                open_app(layout)
        raise
    refuse_live_work(layout)
    run(
        candidate / "Contents/MacOS/agentnave-tray",
        "--activate-embedded-service",
        layout.app_data,
    )
    switch_bundle(candidate, layout.app)
    write_json(layout.control / "current.json", build)
    if build["dogfood"]:
        write_json(layout.app_data / "dogfood.json", build)
    else:
        (layout.app_data / "dogfood.json").unlink(missing_ok=True)
    record["phase"] = "installed"
    write_json(layout.journal, record)
    open_app(layout)


def restore_control(layout: Layout, backup: Path) -> None:
    for name in (*CONTROL_FILES, *(f"service/{name}" for name in SERVICE_FILES)):
        source = backup / "control" / name
        target = layout.app_data / name
        if source.is_file():
            replace_file(target, source.read_bytes(), stat.S_IMODE(source.stat().st_mode))
        else:
            target.unlink(missing_ok=True)


def check_data_root(layout: Layout, record: Recovery) -> None:
    if record["data_root"] != str(layout.data):
        raise InstallError(f"请沿用这次安装的数据目录：AGENTNAVE_DATA_DIR={record['data_root']}")


def rollback(layout: Layout, dry_run: bool) -> None:
    refuse_tray_terminal()
    refuse_live_work(layout)
    if dry_run:
        rollback_point(layout)
        show_status(layout)
        return
    with transaction_lock(layout):
        record, backup = rollback_point(layout)
        with tempfile.TemporaryDirectory(prefix=".agentnave-", dir=layout.app.parent) as staging:
            restored = Path(staging) / layout.app.name
            if record["had_app"]:
                copy_bundle(backup / "AgentNave.app", restored)
            refuse_live_work(layout)
            record["phase"] = "rolling-back"
            write_json(layout.journal, record)
            stop_app(layout)
            if record["had_app"]:
                switch_bundle(restored, layout.app)
            elif layout.app.exists():
                os.replace(layout.app, restored)
            restore_control(layout, backup)
            open_app(layout)
            layout.journal.unlink()
    show_status(layout)


def rollback_point(layout: Layout) -> tuple[Recovery, Path]:
    record = recovery(layout)
    if record is None:
        raise InstallError("没有可回滚的本机安装")
    check_data_root(layout, record)
    backup = layout.control / record["directory"]
    if not (backup / "data").is_dir() or (
        record["had_app"] and not (backup / "AgentNave.app").is_dir()
    ):
        raise InstallError(f"恢复备份不完整：{backup}")
    saved = json_file(backup / "control/service/active.json")
    bin_path = saved.get("bin")
    if saved and (not isinstance(bin_path, str) or not Path(bin_path).is_file()):
        raise InstallError(f"原服务槽位不完整：{backup}")
    if (
        record["phase"] == "installed"
        and active_version(layout) != record["target"]["install_version"]
    ):
        raise InstallError(f"当前服务已被其他安装替换，备份位于 {backup}")
    if record["schema_changes"] and (changed := data_changes(layout.data, backup / "data")):
        raise InstallError(
            "切换后有新增或修改的数据："
            + "，".join(changed)
            + f"。请先决定如何处理这些数据。备份位于 {backup / 'data'}"
        )
    return record, backup


def collect_slots(layout: Layout, dry_run: bool) -> list[str]:
    record = recovery(layout)
    if record and record["phase"] != "installed":
        raise InstallError("上次切换未完成，请先运行 rollback")
    active = active_version(layout)
    if active is None and (layout.service / "bin/agentnave-mcp").exists():
        raise InstallError("启动器存在，但当前服务指向缺失，已停止清理")
    protected = {active, record["before_version"] if record else None}
    removed: list[str] = []
    for path in sorted(layout.service.glob("*+*")):
        version = path.name
        if (
            version in protected
            or not LOCAL_VERSION.fullmatch(version)
            or path.is_symlink()
            or not path.is_dir()
            or not (path / "gc-v1").is_file()
            or (path / "gc-v1").read_bytes() != b"1"
        ):
            continue
        lease = layout.service / ".leases" / f"{version}.lock"
        if lease.is_symlink() or not lease.is_file():
            continue
        with lease.open("r+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            if active_version(layout) != active:
                raise InstallError("服务指向已变化，已停止清理")
            if not dry_run:
                with tempfile.TemporaryDirectory(prefix=".retired-", dir=layout.service) as retired:
                    path.rename(Path(retired) / version)
            removed.append(version)
    return removed


def show_status(layout: Layout) -> None:
    record = recovery(layout)
    dogfood_path = layout.app_data / "dogfood.json"
    dogfood = None
    with suppress(ValueError, OSError, InstallError):
        dogfood = json_file(dogfood_path) or None
    value = {
        "app": str(layout.app),
        "active_version": active_version(layout),
        "dogfood_file_exists": dogfood_path.exists() or dogfood_path.is_symlink(),
        "dogfood": dogfood,
        "current": json_file(layout.control / "current.json") or None,
        "rollback": record,
        "reconnect_hosts": reconnect_hosts(layout),
    }
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    add = commands.add_parser("install")
    add.add_argument("--ref", required=True)
    add.add_argument(
        "--dogfood", action="store_true", help="为已合入 origin/main 的构建启用试跑标识"
    )
    commands.add_parser("status")
    for command in ("install", "rollback", "cleanup"):
        sub = add if command == "install" else commands.add_parser(command)
        sub.add_argument("--dry-run", action="store_true", help="只检查，不修改文件或运行 App")
    args = parser.parse_args(argv)
    try:
        layout = Layout.from_env()
        match args.action:
            case "install":
                install(layout, args.ref, args.dogfood, args.dry_run)
            case "status":
                show_status(layout)
            case "rollback":
                rollback(layout, args.dry_run)
            case "cleanup":
                if args.dry_run:
                    removed = collect_slots(layout, True)
                else:
                    with transaction_lock(layout):
                        removed = collect_slots(layout, False)
                print(json.dumps({"eligible" if args.dry_run else "removed": removed}))
            case _:
                parser.error("未知本机安装操作")
    except (InstallError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"本机安装操作失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
