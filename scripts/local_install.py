"""macOS local installation transaction. Invoke via install_local.sh."""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import json
import os
import plistlib
import re
import shlex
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
from email.parser import BytesHeaderParser
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

if __package__:
    from .local_install_data import data_changes, db_versions, snapshot_data
else:  # Run as a script by install_local.sh, even with PYTHONSAFEPATH=1.
    _script_dir = str(Path(__file__).resolve().parent)
    if _script_dir not in sys.path:
        sys.path.insert(0, _script_dir)
    from local_install_data import data_changes, db_versions, snapshot_data

APP_ID = "io.github.timwongup.agentnave"
APP_PATH = Path("/Applications/AgentNave.app")
ROOT = Path(__file__).resolve().parent.parent
LIVE_FRESH = 10
RECEIPT_FRESH = 20
BACKUP_GRACE = 7 * 24 * 60 * 60
# Backups kept in all, the active recovery point (rollback.json) included.
KEEP_BACKUPS = 2
SCHEMA_FILES = (
    "src/agentnave/db.py",
    "src/agentnave/schema.sql",
    "src/agentnave/retention-candidate.sql",
    "src/agentnave/isolated/store.py",
    "src/agentnave/collab/mail_db.py",
    "apps/tray/src/db.rs",
    "apps/tray/src/isolated/store.rs",
    "apps/tray/src/manage/mail.rs",
    "apps/tray/src/usage/db.rs",
)
RELEASE_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
LOCAL_VERSION = re.compile(RELEASE_VERSION + r"\+[a-z0-9]+(?:\.[a-z0-9]+)*")
BACKUP_NAME = re.compile(r"backup-[a-z0-9_]+")
FIXED_LAUNCHER = "bin/agentnave-mcp"
SERVICE_FILES = ("active.json", FIXED_LAUNCHER, "install-history.json")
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
    db_versions: NotRequired[dict[str, int]]


@dataclass(frozen=True)
class Layout:
    repo: Path
    app: Path
    app_id: str
    app_data: Path
    data: Path
    default_data: Path
    app_data_symlink: bool = False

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
        support = home / "Library/Application Support"
        app_data_raw = support / app_id
        app_data_symlink = any(
            candidate.is_symlink() for candidate in (home / "Library", support, app_data_raw)
        )
        app_data = app_data_raw.resolve()
        if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", app_id):
            raise InstallError("应用标识无效")
        if app.suffix != ".app":
            raise InstallError("目标 App 路径须以 .app 结尾")
        defaults = (APP_PATH.resolve(), (support / APP_ID).resolve(), default_data.resolve())
        targets = (app, app_data, data)
        official = tuple(
            same_path(target, default) for target, default in zip(targets, defaults, strict=True)
        )
        official_id = app_id.casefold() == APP_ID.casefold()
        if not (
            (all(official) and official_id)
            or (
                not any(official)
                and not official_id
                and not any(
                    paths_overlap(target, default) for target in targets for default in defaults
                )
            )
        ):
            raise InstallError(
                "正式 App、应用支持目录和 Studio 数据根须一起使用默认路径。"
                "副本演练请同时设置独立的 AGENTNAVE_LOCAL_APP_PATH、"
                "AGENTNAVE_LOCAL_APP_ID 和 AGENTNAVE_DATA_DIR。"
            )
        if (
            paths_overlap(app, app_data)
            or paths_overlap(app, data)
            or paths_overlap(app_data, data)
        ):
            raise InstallError("App、应用支持目录和 Studio 数据目录必须分开")
        if not official_id and any(
            not (app_data / part).resolve().is_relative_to(app_data)
            for part in ("service", "service/bin", "local-install")
        ):
            raise InstallError("副本演练的启动器和回滚目录须留在独立的应用支持目录内")
        return cls(
            ROOT,
            app,
            app_id,
            app_data,
            data,
            default_data.resolve(),
            app_data_symlink=app_data_symlink,
        )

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


def paths_overlap(first: Path, second: Path) -> bool:
    return same_path(first, second) or first in second.parents or second in first.parents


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
    if not isinstance(directory, str) or not BACKUP_NAME.fullmatch(directory):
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
                # A relay that follows the active version switches by itself (ADR-0164).
                and (receipt.get("follows_active") is not True or receipt.get("update_failed"))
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


def schema_baselines(layout: Layout) -> list[str] | None:
    manifest = layout.service / "active.json"
    has_app = layout.app.exists()
    has_manifest = manifest.exists() or manifest.is_symlink()
    if not has_app and not has_manifest:
        return []
    active = active_version(layout)
    app_version = bundle_info(layout.app).get("CFBundleShortVersionString") if has_app else None
    current = json_file(layout.control / "current.json")
    previous = current.get("commit")
    if (
        active
        and current.get("install_version") == active
        and isinstance(previous, str)
        and (not has_app or app_version == active.partition("+")[0])
    ):
        result = git(
            layout,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{previous}^{{commit}}",
            check=False,
        )
        if result.returncode == 0:
            return [result.stdout.strip()]
    # The tray and service own different databases. If their release versions differ, compare
    # against both. A build suffix is part of the identity and cannot resolve to a release tag.
    versions: set[str] = {app_version} if isinstance(app_version, str) else set()
    if (has_app and not versions) or (has_manifest and not active):
        return None
    if active:
        versions.add(active)
    baselines: list[str] = []
    for version in sorted(versions):
        result = git(
            layout,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"refs/tags/v{version}^{{commit}}",
            check=False,
        )
        if result.returncode != 0:
            return None
        baselines.append(result.stdout.strip())
    return baselines


def schema_check(layout: Layout, commit: str, dogfood: bool) -> list[str]:
    # Only a trial on the real data root must prove the schema is unchanged. A merged release may
    # migrate it after the backup; rollback then refuses databases whose user_version rose.
    strict = dogfood and same_path(layout.data, layout.default_data)
    rehearsal = (
        "请用 sqlite3 .backup 制作副本，并同时隔离 App、应用支持目录与 Studio 数据根后演练。"
    )
    if (baselines := schema_baselines(layout)) is None:
        if strict:
            raise InstallError(
                "无法确认旧安装的 SQLite schema 基线。请先运行 git fetch --tags 补齐旧版本 tag。"
                + rehearsal
            )
        # Rollback must compare the saved data even if the older schema could not be identified.
        return ["旧安装的 SQLite schema 基线未知"]
    changes = sorted(
        {
            path
            for previous in baselines
            for path in git(
                layout, "diff", "--name-only", previous, commit, "--", *SCHEMA_FILES
            ).stdout.splitlines()
        }
    )
    if changes and strict:
        raise InstallError("SQLite schema 相关文件有变化：" + "，".join(changes) + "。" + rehearsal)
    return changes


def plan(layout: Layout, ref: str, dogfood: bool) -> tuple[str, list[str]]:
    refuse_tray_terminal()
    refuse_live_work(layout)
    record = recovery(layout)
    if record and record["phase"] != "installed":
        raise InstallError("上次切换未完成，请先运行 rollback")
    if record:
        check_data_root(layout, record)
    commit = resolve_commit(layout, ref)
    if not dogfood:
        main = resolve_commit(layout, "origin/main")
        if git(layout, "merge-base", "--is-ancestor", commit, main, check=False).returncode:
            raise InstallError(
                "正式安装仅接受已合入 origin/main 的提交；试跑未合并分支请加 --dogfood"
            )
    if git(
        layout, "cat-file", "-e", f"{commit}:apps/tray/src/update/local.rs", check=False
    ).returncode:
        raise InstallError("此提交尚未包含本机安装入口，请指定包含该入口的提交")
    if layout.app.exists() and bundle_info(layout.app).get("CFBundleIdentifier") != layout.app_id:
        raise InstallError(f"目标路径已有其他应用：{layout.app}")
    if layout.app.is_symlink():
        raise InstallError(f"目标 App 是符号链接：{layout.app}")
    return commit, schema_check(layout, commit, dogfood)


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


def _find_cargo_dir(
    *, home: Path | None = None, system_dirs: Sequence[Path] | None = None
) -> Path | None:
    """Locate a macOS cargo bin directory outside PATH so the error can suggest the exact export."""
    user_home = home if home is not None else Path.home()
    candidates: list[Path] = [user_home / ".cargo/bin"]
    if system_dirs is None:
        candidates.extend((Path("/opt/homebrew/opt/rustup/bin"), Path("/usr/local/opt/rustup/bin")))
    else:
        candidates.extend(system_dirs)
    toolchains = user_home / ".rustup/toolchains"
    with suppress(OSError):
        if toolchains.is_dir():
            dirs = sorted(
                (p / "bin" for p in toolchains.iterdir() if p.is_dir()),
                key=lambda p: (not p.parent.name.startswith("stable-"), p.parent.name),
            )
            candidates.extend(dirs)
    for directory in candidates:
        cargo = directory / "cargo"
        if cargo.is_file() and os.access(cargo, os.X_OK):
            return directory
    return None


def require_build_tools(
    path: str | None = None,
    *,
    home: Path | None = None,
    system_dirs: Sequence[Path] | None = None,
) -> None:
    """Verify build prerequisites exist on PATH before archiving or invoking Tauri CLI."""
    search_path = os.environ.get("PATH") if path is None else path
    if shutil.which("cargo", path=search_path) is None:
        found = _find_cargo_dir(home=home, system_dirs=system_dirs)
        if found is not None:
            raise InstallError(
                f"PATH 中未找到 cargo（本机已发现 {found}）。"
                f'请先执行 export PATH={shlex.quote(str(found))}:"$PATH" 后重试'
            )
        raise InstallError(
            "PATH 中未找到 cargo，请先安装 Rust 工具链（如 rustup）或将 cargo 所在目录加入 PATH 后重试"
        )
    if shutil.which("npx", path=search_path) is None:
        raise InstallError("PATH 中未找到 npx，请先安装 Node.js 或将 npx 所在目录加入 PATH 后重试")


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
        "db_versions": db_versions(backup / "data"),
    }


def reusable_point(layout: Layout) -> Recovery | None:
    """The rollback point to keep when replacing a trial, or None to take a fresh backup."""
    record = recovery(layout)
    target = cast(dict[str, object], record["target"]) if record else {}
    if record and not (
        isinstance(target.get("commit"), str)
        and isinstance(target.get("install_version"), str)
        and isinstance(target.get("dogfood"), str | None)
    ):
        raise InstallError(
            f"恢复记录的目标版本信息已损坏，无法确认现装的是哪一版，已停止安装：{layout.journal}"
        )
    if record is None or record["phase"] != "installed" or not target["dogfood"]:
        marker = layout.app_data / "dogfood.json"
        if (
            marker.exists()
            or marker.is_symlink()
            or json_file(layout.control / "current.json").get("dogfood")
        ):
            # Backing up now would save a trial build as the build to roll back to.
            raise InstallError(
                "现装的是试跑版，但没有记录试跑前的恢复点，无法确认可退回的正式版，已停止安装。"
                f"缺少有效的恢复记录 {layout.journal}；请检查试跑标记 {marker}、"
                f"{layout.control / 'current.json'} 和 {layout.control} 下的 backup-* 备份，"
                "并从原备份恢复既有记录后重试"
            )
        return None
    backup = check_backup(layout, record)
    if "db_versions" in record and db_versions(backup / "data") != record["db_versions"]:
        raise InstallError(f"恢复备份中的数据库与记录不一致，已停止安装：{backup}")
    info: object = None
    with suppress(OSError, ValueError, subprocess.SubprocessError):
        binary = layout.app / "Contents/MacOS/agentnave-tray"
        info = json.loads(subprocess.check_output((binary, "--local-install-info"), timeout=30))
    if (
        active_version(layout) != target["install_version"]
        or json_file(layout.control / "current.json") != target
        or json_file(layout.app_data / "dogfood.json") != target
        or not isinstance(info, dict)
        or cast(dict[str, object], info).get("install_version") != target["install_version"]
        or cast(dict[str, object], info).get("dogfood") != target["dogfood"]
    ):
        # Never take a backup of an unidentified state as the new rollback point.
        raise InstallError(
            "当前 App 或服务与试跑记录不一致（可能被外部替换），已停止安装。"
            f"请核对后再运行 rollback，恢复备份位于 {backup}"
        )
    saved = json_file(backup / "control/local-install/current.json")
    if saved.get("dogfood") or (backup / "control/dogfood.json").is_file():
        print(f"注意：沿用的恢复点是旧安装器留下的试跑版：{backup}", file=sys.stderr)
    return record


def install(layout: Layout, ref: str, dogfood: bool, dry_run: bool) -> None:
    if dry_run:
        commit, schema = plan(layout, ref, dogfood)
        point = reusable_point(layout)
        require_build_tools()
        print(
            json.dumps(
                {
                    "commit": commit,
                    "build_id": f"t{commit}",
                    "dogfood": f"{ref}@{commit[:7]}" if dogfood else None,
                    "schema_changes": schema,
                    "reuse_backup": point["directory"] if point else None,
                },
                ensure_ascii=False,
            )
        )
        return
    refuse_tray_terminal()
    with transaction_lock(layout), tempfile.TemporaryDirectory() as workspace:
        commit, _ = plan(layout, ref, dogfood)
        reusable_point(layout)  # Fail before the build; checked again after the App stops.
        require_build_tools()
        label = f"{ref}@{commit[:7]}" if dogfood else None
        app = build_app(layout, commit, label, Path(workspace))
        build = build_info(app, commit, label)
        run(app / "Contents/MacOS/agentnave-tray", "--prepare-embedded-service", layout.app_data)
        layout.app.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".agentnave-", dir=layout.app.parent) as staging:
            candidate = Path(staging) / layout.app.name
            copy_bundle(app, candidate)
            _, schema = plan(layout, commit, dogfood)
            if schema and not dogfood:
                print(
                    "检测到数据库相关变化（或旧基线未知），切换前会自动备份；"
                    "切换后若库版本升高或非临时数据发生变化，rollback 会拒绝回滚",
                    file=sys.stderr,
                )
            preserved = prepare_switch(layout, candidate, build, schema)
        tidy_after_install(layout, preserved=preserved)
    show_status(layout)


def tidy_after_install(layout: Layout, *, preserved: str | None = None) -> None:
    """Retire unused slots and surplus backups; the install already succeeded either way."""
    extra = (preserved,) if preserved else ()
    try:
        slots = collect_slots(layout, False)
        backups = collect_backups(layout, False, extra_protected=extra)
    except Exception as exc:
        print(f"警告：安装已完成，但清理旧槽位或备份失败：{exc}", file=sys.stderr)
        return
    if slots or backups:
        print(f"已清理旧槽位 {slots} 与旧备份 {backups}", file=sys.stderr)


def prepare_switch(layout: Layout, candidate: Path, build: Build, schema: list[str]) -> str | None:
    backup: Path | None = None
    stopped = False
    preserved: str | None = None
    try:
        stopped = stop_app(layout)
        refuse_live_work(layout)
        if point := reusable_point(layout):
            # Replacing a trial keeps the backup taken before the first trial, so rollback still
            # returns to the build that ran before the trials. Its data and slots stay untouched.
            changes = sorted({*point["schema_changes"], *schema})
            record: Recovery = {
                **point,
                "phase": "switching",
                "target": build,
                "schema_changes": changes,
            }
            if changes and not build["dogfood"]:
                # A merged build may migrate the data written during the trials. Snapshot it now so
                # rollback keeps it and only judges changes made after this switch.
                preserved = point["directory"]
                backup = Path(tempfile.mkdtemp(prefix="backup-", dir=layout.control))
                record = refresh_point(layout, record, backup)
            print(f"沿用试跑前的 App 与服务恢复点：{point['directory']}", file=sys.stderr)
        else:
            backup = Path(tempfile.mkdtemp(prefix="backup-", dir=layout.control))
            record = backup_switch(layout, backup, build, schema)
        refuse_live_work(layout)
        write_json(layout.journal, record)
    except BaseException:
        # An interrupt just after publication must leave the published recovery point intact.
        published = recovery(layout)
        if not published or published["target"] != build:
            if backup is not None:
                shutil.rmtree(backup)
            if stopped:
                open_app(layout)
        raise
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
    return preserved


def refresh_point(layout: Layout, record: Recovery, backup: Path) -> Recovery:
    """Copy the saved App and control files of a recovery point beside a fresh data snapshot."""
    saved = layout.control / record["directory"]
    if record["had_app"]:
        copy_bundle(saved / "AgentNave.app", backup / "AgentNave.app")
    if (saved / "control").is_dir():
        shutil.copytree(saved / "control", backup / "control", symlinks=True)
    snapshot_data(layout.data, backup / "data")
    # Preserve the pre-trial build's schema compatibility boundary instead of replacing it with
    # the newer data snapshot's user_version, which a trial build may already have raised.
    baseline = record["db_versions"] if "db_versions" in record else db_versions(saved / "data")
    return {**record, "directory": backup.name, "db_versions": baseline}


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


def host_config_paths(layout: Layout) -> set[Path]:
    # Read the same user-level locations as the tray registry without starting the candidate App.
    home = Path.home()
    paths = {
        home / ".claude.json",
        home / "Library/Application Support/Claude/claude_desktop_config.json",
    }
    project_files = (
        ".mcp.json",
        ".codex/config.toml",
        ".grok/config.toml",
        ".pi/mcp.json",
        "zcode.json",
        ".zcode/config.json",
    )
    project = Path.cwd()
    while True:
        paths.update(project / rel for rel in project_files)
        if (project / ".git").exists() or project.parent == project:
            break
        project = project.parent
    accounts = json_file(layout.data / "accounts.json").get("accounts")
    if isinstance(accounts, list):
        for entry in accounts:
            if isinstance(entry, dict) and entry.get("provider") == "claude":
                directory = entry.get("dir")
                if isinstance(directory, str) and directory:
                    paths.add(Path(directory).expanduser() / ".claude.json")
    specs = (
        ("zcode", None, ".zcode", "cli/config.json"),
        ("codex", "CODEX_HOME", ".codex", "config.toml"),
        ("claude", "CLAUDE_CONFIG_DIR", ".claude", ".claude.json"),
        ("codebuddy", "CODEBUDDY_CONFIG_DIR", ".codebuddy", ".mcp.json"),
        ("workbuddy", "WORKBUDDY_CONFIG_DIR", ".workbuddy", "mcp.json"),
        ("grok", "GROK_HOME", ".grok", "config.toml"),
        ("antigravity", None, ".gemini/config", "mcp_config.json"),
        ("pi", "PI_CODING_AGENT_DIR", ".pi/agent", "mcp.json"),
        ("deepseek", "DSH_HOME", ".dsh", "cordis.patch.yml"),
        ("hermes", "HERMES_HOME", ".hermes", "config.yaml"),
    )
    settings = json_file(layout.app_data / "hosts.json")
    for host, variable, default, file in specs:
        paths.add(home / default / file)
        root_setting = settings.get(host)
        root = (
            cast(dict[str, object], root_setting).get("root")
            if isinstance(root_setting, dict)
            else None
        )
        env = os.environ.get(variable) if variable else None
        for value in (root, env):
            if isinstance(value, str) and (directory := Path(value).expanduser()).is_absolute():
                paths.add(directory / file)
                if host == "hermes":
                    paths.update(directory.glob("profiles/*/config.yaml"))
    t3 = Path(os.environ.get("T3CODE_HOME") or home / ".t3")
    for pattern in (
        ".codex*/config.toml",
        ".codex*/*/config.toml",
        ".hermes/profiles/*/config.yaml",
    ):
        paths.update(home.glob(pattern))
    paths.update(t3.glob("userdata/providers/antigravity/*/config/mcp_config.json"))
    return paths


def guard_first_launcher_removal(layout: Layout, backup: Path) -> None:
    launcher = layout.service / FIXED_LAUNCHER
    if (backup / "control/service" / FIXED_LAUNCHER).is_file():
        return
    if not (launcher.exists() or launcher.is_symlink()):
        return
    # Conservative, format-independent detection. A malformed config can still reference the path.
    candidates = {str(launcher)}
    if launcher.is_relative_to(Path.home()):
        candidates.add("~/" + launcher.relative_to(Path.home()).as_posix())
    spellings = candidates | {
        json.dumps(value, ensure_ascii=ascii_only)[1:-1]
        for value in candidates
        for ascii_only in (True, False)
    }
    reference = re.compile(
        r"(?<![\w/])(?:" + "|".join(map(re.escape, spellings)) + r""")(?=$|[\s'",}\]])"""
    )
    affected: list[str] = []
    for path in sorted(host_config_paths(layout)):
        if path.is_file() and reference.search(path.read_text(encoding="utf-8")):
            affected.append(str(path))
    if affected:
        raise InstallError(
            "以下宿主配置仍引用固定启动器。请先在宿主移除或切回接入，再回滚：\n"
            + "\n".join(affected)
        )


def executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def launcher_python(binary: Path) -> Path | None:
    if not executable(binary):
        return None
    with binary.open(encoding="utf-8") as file:
        shebang = file.readline(4096).strip()
        if not shebang.startswith("#!"):
            return None
        if shebang == "#!/bin/sh":
            # uv uses this polyglot wrapper when the interpreter path needs shell quoting.
            words = shlex.split(file.readline(4096))
            if len(words) != 4 or words[0] != "exec" or words[2:] != ["$0", "$@"]:
                return None
            return Path(words[1])
        return Path(shebang[2:])


def old_slot_ready(layout: Layout, version: object, binary: object) -> bool:
    if (
        not isinstance(version, str)
        or not (re.fullmatch(RELEASE_VERSION, version) or LOCAL_VERSION.fullmatch(version))
        or not isinstance(binary, str)
    ):
        return False
    slot = layout.service / version
    environment = slot / "tools/agentnave"
    with suppress(OSError, ValueError):
        if not same_path(Path(binary), slot / FIXED_LAUNCHER):
            return False
        interpreter = launcher_python(Path(binary))
        if (
            interpreter is None
            or not interpreter.is_absolute()
            or interpreter.parent.resolve() != (environment / "bin").resolve()
            or not executable(interpreter)
        ):
            return False
        for metadata in environment.glob(
            f"lib/python*/site-packages/agentnave-{version}.dist-info/METADATA"
        ):
            with metadata.open("rb") as file:
                headers = BytesHeaderParser().parse(file)
            if headers["Name"] == "agentnave" and headers["Version"] == version:
                return True
    return False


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
    backup = check_backup(layout, record)
    if (
        record["phase"] == "installed"
        and active_version(layout) != record["target"]["install_version"]
    ):
        raise InstallError(f"当前服务已被其他安装替换，备份位于 {backup}")
    check_current_data(record, backup / "data", layout.data)
    guard_first_launcher_removal(layout, backup)
    return record, backup


def check_backup(layout: Layout, record: Recovery) -> Path:
    check_data_root(layout, record)
    backup = layout.control / record["directory"]
    if not (backup / "data").is_dir() or (
        record["had_app"] and not (backup / "AgentNave.app").is_dir()
    ):
        raise InstallError(f"恢复备份不完整：{backup}")
    saved_manifest = backup / "control/service/active.json"
    saved = json_file(saved_manifest)
    if (saved_manifest.exists() or record["before_version"] is not None) and (
        saved.get("version") != record["before_version"]
        or not old_slot_ready(layout, saved.get("version"), saved.get("bin"))
    ):
        raise InstallError(f"原服务槽位不完整，无法恢复启动器、Python 环境或包元数据：{backup}")
    return backup


def check_current_data(record: Recovery, saved: Path, root: Path) -> None:
    with tempfile.TemporaryDirectory() as directory:
        current = Path(directory) / "current"
        snapshot_data(root, current)
        # The old App and service cannot open a database a newer build has migrated.
        before = record["db_versions"] if "db_versions" in record else db_versions(saved)
        after = db_versions(current)
        if raised := [f"{n} ({v} -> {after[n]})" for n, v in before.items() if after.get(n, v) > v]:
            raise InstallError(
                "数据库版本已升高，旧版无法读取，已拒绝回滚："
                + "，".join(raised)
                + f"。备份位于 {saved}"
            )
        if record["schema_changes"] and (changed := data_changes(current, saved)):
            raise InstallError(
                "切换后有新增或修改的数据："
                + "，".join(changed)
                + f"。请先决定如何处理这些数据。备份位于 {saved}"
            )


def _require_managed_dir(layout: Layout, directory: Path) -> None:
    """Refuse to prune inside symlinked or external app-support directories."""
    if layout.app_data_symlink or layout.app_data.is_symlink() or directory.is_symlink():
        raise InstallError(f"清理目录不能为符号链接：{directory}")
    if directory.exists() and not directory.resolve().is_relative_to(layout.app_data.resolve()):
        raise InstallError(f"清理目录超出应用支持目录范围：{directory}")


def collect_slots(layout: Layout, dry_run: bool) -> list[str]:
    _require_managed_dir(layout, layout.service)
    record = recovery(layout)
    if record and record["phase"] != "installed":
        raise InstallError("上次切换未完成，请先运行 rollback")
    active = active_version(layout)
    if active is None and (layout.service / FIXED_LAUNCHER).exists():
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


def collect_backups(
    layout: Layout, dry_run: bool, *, extra_protected: Sequence[str] = ()
) -> list[str]:
    _require_managed_dir(layout, layout.control)
    record = recovery(layout)
    protected = record["directory"] if record else None
    protected_names = ({protected} if protected else set()) | set(extra_protected)
    kept_protected = sum(
        1
        for name in protected_names
        if (layout.control / name).is_dir() and not (layout.control / name).is_symlink()
    )
    cutoff = time.time() - BACKUP_GRACE
    candidates: list[tuple[float, str, Path]] = []
    for path in layout.control.glob("backup-*"):
        if (
            path.name in protected_names
            or not BACKUP_NAME.fullmatch(path.name)
            or path.is_symlink()
            or not path.is_dir()
        ):
            continue
        candidates.append((path.stat().st_mtime, path.name, path))
    # Newest first; the name breaks mtime ties so the same backups always stay.
    candidates.sort(reverse=True)
    room = max(0, KEEP_BACKUPS - kept_protected)
    removed: list[str] = []
    for index, (mtime, name, path) in enumerate(candidates):
        if index < room and mtime > cutoff:
            continue
        if not dry_run:
            shutil.rmtree(path)
        removed.append(name)
    return sorted(removed)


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
        "--dogfood",
        action="store_true",
        help="允许试跑未合并分支或候选提交（带试跑标识、禁在线更新，默认数据根严拦 schema 变化）",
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
                    backups = collect_backups(layout, True)
                else:
                    with transaction_lock(layout):
                        removed = collect_slots(layout, False)
                        backups = collect_backups(layout, False)
                print(
                    json.dumps(
                        {"eligible" if args.dry_run else "removed": removed, "backups": backups}
                    )
                )
            case _:
                parser.error("未知本机安装操作")
    except (InstallError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"本机安装操作失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
