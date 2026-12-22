"""Install a merged AgentNave commit on Windows: the tray and the service it embeds.

A build from CI carries the plain release number, so the tray never replaces a service already
installed under that number. This builds the tray with the commit as its build number, puts its
service in a slot of its own, installs the App over the old one, then switches the service.
Formal builds only: there is no trial build and no rollback.

    uv run --no-project --python 3.12 python scripts/install_windows.py install --ref main [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import cast

APP_ID = "io.github.timwongup.agentnave"
TAURI_CLI = "@tauri-apps/cli@2.12.3"
TRAY = "agentnave-tray.exe"
# The server only publishes a live view while work runs (as in local_install.py).
LIVE_FRESH = 10
STOP_WAIT = 10


class InstallError(Exception):
    pass


class Layout:
    def __init__(self, env: dict[str, str], home: Path, repo: Path) -> None:
        self.repo = repo
        self.app_data = Path(env["APPDATA"]) / APP_ID
        self.data = Path(env.get("AGENTNAVE_DATA_DIR") or home / ".agentnave")
        self.app = Path(env["LOCALAPPDATA"]) / "AgentNave" / TRAY


def run(*args: str | Path, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    subprocess.run([str(arg) for arg in args], check=True, cwd=cwd, env=env)


def resolve_commit(layout: Layout, ref: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(layout.repo),
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{ref}^{{commit}}",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def live_work(data: Path, now: float | None = None) -> list[str]:
    now = time.time() if now is None else now
    try:
        paths = sorted((data / "live").iterdir())
    except FileNotFoundError:
        return []
    fresh: list[str] = []
    for path in paths:
        try:
            if path.suffix == ".json" and abs(now - path.lstat().st_mtime) <= LIVE_FRESH:
                fresh.append(path.name)
        except FileNotFoundError:
            continue
    return fresh


def refuse_live_work(layout: Layout) -> None:
    if fresh := live_work(layout.data):
        raise InstallError("还有正在运行的任务，请等任务结束：" + "，".join(fresh))


def build_env(environ: dict[str, str], commit: str, target: Path) -> dict[str, str]:
    env = {
        key: value
        for key, value in environ.items()
        if key not in ("AGENTNAVE_PREVIEW", "AGENTNAVE_DOGFOOD", "TAURI_CONFIG")
        and not key.startswith("TAURI_SIGNING_")
    }
    env["AGENTNAVE_BUILD_ID"] = f"t{commit}"
    env["CARGO_TARGET_DIR"] = str(target)
    return env


def build(layout: Layout, commit: str, workspace: Path) -> tuple[Path, Path]:
    archive = workspace / "source.tar"
    run("git", "-C", layout.repo, "archive", "-o", archive, commit)
    source = workspace / "source"
    with tarfile.open(archive) as tar:
        tar.extractall(source, filter="data")
    target = workspace / "target"
    npx = shutil.which("npx")
    if npx is None:
        raise InstallError("未找到 npx，请先安装 Node.js")
    run(
        npx,
        "--yes",
        TAURI_CLI,
        "build",
        "--ci",
        "--bundles",
        "nsis",
        cwd=source / "apps/tray",
        env=build_env(dict(os.environ), commit, target),
    )
    installers = sorted((target / "release/bundle/nsis").glob("*-setup.exe"))
    if len(installers) != 1:
        raise InstallError(f"构建产物里应有一个安装包，实际 {len(installers)} 个")
    return target / "release" / TRAY, installers[0]


def tray(binary: Path, *args: str | Path) -> str:
    """Run the tray's installer entry. A GUI-subsystem exe has no console: errors come by pipe."""
    done = subprocess.run(
        [str(binary), *(str(arg) for arg in args)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode != 0:
        raise InstallError(
            f"{binary.name} {args[0]} 失败：{done.stderr.strip() or done.returncode}"
        )
    return done.stdout


def install_info(binary: Path) -> dict[str, object]:
    return json.loads(tray(binary, "--local-install-info"))


def check_info(info: dict[str, object], commit: str) -> str:
    version = info.get("install_version")
    if not isinstance(version, str) or not version.endswith(f"+t{commit}") or info.get("dogfood"):
        raise InstallError(f"构建产物的版本与目标提交不匹配：{version}")
    return version


def tray_running() -> bool:
    # Bytes: the "no tasks" line is in the system's code page.
    rows = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {TRAY}", "/FO", "CSV", "/NH"],
        check=True,
        capture_output=True,
    ).stdout
    return TRAY.lower().encode() in rows.lower()


def stop_tray() -> None:
    if not tray_running():
        return
    # The tray only hides its window on close; the updater ends it the same hard way.
    subprocess.run(["taskkill", "/F", "/IM", TRAY], check=False, capture_output=True)
    deadline = time.monotonic() + STOP_WAIT
    while tray_running():
        if time.monotonic() >= deadline:
            raise InstallError("AgentNave 未退出，请从托盘菜单退出后重试")
        time.sleep(0.2)


def start_tray(layout: Layout) -> None:
    # Started through Explorer so it outlives this script's process group.
    if layout.app.is_file():
        subprocess.run(["explorer.exe", str(layout.app)], check=False)


def active_version(layout: Layout) -> str | None:
    try:
        value = json.loads((layout.app_data / "service" / "active.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    version = cast(dict[str, object], value).get("version")
    return version if isinstance(version, str) else None


def install(layout: Layout, ref: str, dry_run: bool) -> None:
    if os.environ.get("AGENTNAVE_TRAY_TERMINAL"):
        raise InstallError("请在独立终端运行，安装会关闭托盘及其内嵌终端")
    commit = resolve_commit(layout, ref)
    if dry_run:
        print(
            json.dumps(
                {
                    "commit": commit,
                    "build_id": f"t{commit}",
                    "active": active_version(layout),
                    "live_work": live_work(layout.data),
                },
                ensure_ascii=False,
            )
        )
        return
    refuse_live_work(layout)
    with tempfile.TemporaryDirectory(
        prefix="agentnave-install-", ignore_cleanup_errors=True
    ) as workspace:
        binary, installer = build(layout, commit, Path(workspace))
        version = check_info(install_info(binary), commit)
        # Its own slot: nothing running uses it yet.
        tray(binary, "--prepare-embedded-service", layout.app_data)
        stop_tray()
        try:
            refuse_live_work(layout)
            # The App first: if it fails, the old App keeps the service it was running with.
            run(installer, "/S")
            if check_info(install_info(layout.app), commit) != version:
                raise InstallError("安装后的 App 与构建产物版本不一致")
            tray(layout.app, "--activate-embedded-service", layout.app_data)
        finally:
            # Back up even when a step failed.
            start_tray(layout)
    print(
        json.dumps(
            {"commit": commit, "install_version": version, "active": active_version(layout)},
            ensure_ascii=False,
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在 Windows 上安装已合入的 AgentNave 提交")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("install")
    command.add_argument("--ref", required=True)
    command.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if os.name != "nt":
        print("本脚本只支持 Windows；macOS 用 scripts/install_local.sh", file=sys.stderr)
        return 1
    layout = Layout(dict(os.environ), Path.home(), Path(__file__).resolve().parent.parent)
    try:
        install(layout, args.ref, args.dry_run)
    except (InstallError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
