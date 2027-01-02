from __future__ import annotations

import json
import os
import plistlib
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("fcntl")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import local_install as local  # noqa: E402
from scripts import local_install_data as local_data  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS app installation")


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(("git", "-C", repo, *args), text=True).strip()


def commit(repo: Path, name: str, contents: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    git(repo, "add", name)
    git(repo, "commit", "-qm", contents)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def example(tmp_path: Path) -> tuple[local.Layout, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Local Test")
    git(repo, "config", "user.email", "local@example.invalid")
    commit(repo, "apps/tray/src/update/local.rs", "local install support")
    one = commit(repo, "release", "build one")
    two = commit(repo, "release", "build two")
    git(repo, "update-ref", "refs/remotes/origin/main", two)
    data = tmp_path / "data"
    return (
        local.Layout(
            repo,
            tmp_path / "Applications/AgentNave.app",
            "test.agentnave",
            tmp_path / "app data",
            data,
            data,
        ),
        one,
        two,
    )


def fake_bundle(tmp_path: Path, commit_id: str, dogfood: str | None) -> Path:
    app = tmp_path / "built.app"
    binary = app / "Contents/MacOS/agentnave-tray"
    binary.parent.mkdir(parents=True)
    version = f"1.17.0+t{commit_id}"
    info = json.dumps({"install_version": version, "dogfood": dogfood})
    binary.write_text(
        f"""#!/bin/sh
set -eu
case "$1" in
 --local-install-info) printf '%s\\n' '{info}' ;;
 --prepare-embedded-service)
    root="$2/service/{version}"
    env="$root/tools/agentnave"
    metadata="$env/lib/python3.12/site-packages/agentnave-{version}.dist-info"
    mkdir -p "$root/bin" "$2/service/.leases" "$env/bin" "$metadata"
    printf '1' > "$root/gc-v1"
    touch "$2/service/.leases/{version}.lock"
    printf 'Name: agentnave\\nVersion: {version}\\n\\n' > "$metadata/METADATA"
    ln -sf /usr/bin/true "$env/bin/python"
    printf '%s\\n' '#!/bin/sh' "'''exec' '$env/bin/python' \\"\\$0\\" \\"\\$@\\"" "' '''" > "$env/bin/agentnave-mcp"
    chmod +x "$env/bin/agentnave-mcp"
    ln -sf "$env/bin/agentnave-mcp" "$root/bin/agentnave-mcp"
    ;;
 --activate-embedded-service)
    bin="$2/service/{version}/bin/agentnave-mcp"
    mkdir -p "$2/service/bin"
    printf '#!/bin/sh\\nexec "%s" "$@"\\n' "$bin" > "$2/service/bin/agentnave-mcp"
    chmod +x "$2/service/bin/agentnave-mcp"
    printf '{{"version":"%s","bin":"%s"}}\\n' '{version}' "$bin" > "$2/service/active.json"
    ;;
 *) exit 2 ;;
esac
"""
    )
    binary.chmod(0o755)
    (app / "Contents/build").write_text(commit_id)
    (app / "Contents/Info.plist").write_bytes(
        local.plistlib.dumps(
            {"CFBundleIdentifier": "test.agentnave", "CFBundleShortVersionString": "1.17.0"}
        )
    )
    return app


@pytest.fixture
def desktop(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    opened: list[Path] = []

    def build(layout: local.Layout, ref: str, label: str | None, workspace: Path) -> Path:
        return fake_bundle(workspace, ref, label)

    def open_app(layout: local.Layout) -> None:
        if layout.app.exists():
            opened.append(layout.app)

    def ok_tools(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(local, "build_app", build)
    monkeypatch.setattr(local, "open_app", open_app)
    monkeypatch.setattr(local, "require_build_tools", ok_tools)
    return opened


def test_switches_two_merged_builds_and_rolls_back_without_losing_data(
    example: tuple[local.Layout, str, str], desktop: list[Path], capsys: pytest.CaptureFixture[str]
) -> None:
    layout, one, two = example
    layout.data.mkdir()
    db = sqlite3.connect(layout.data / "state.db")
    with db:
        db.execute("PRAGMA journal_mode=wal")
        db.execute("CREATE TABLE sessions (id INTEGER)")
        db.execute("INSERT INTO sessions VALUES (1)")
    (layout.data / "settings.json").write_text("{}")
    (layout.data / "locks").mkdir()
    (layout.data / "locks/lock").touch()

    local.install(layout, one, False, False)
    assert local.active_version(layout) == f"1.17.0+t{one}"
    binary = layout.app / "Contents/MacOS/agentnave-tray"
    assert json.loads(subprocess.check_output((binary, "--local-install-info")))["dogfood"] is None
    launcher = layout.service / "bin/agentnave-mcp"
    first_launcher = launcher.read_bytes()

    receipts = layout.data / "connections"
    receipts.mkdir()
    for name, version, ended in [
        ("codex", one, False),
        ("gemini", two, False),
        ("claude", one, True),
    ]:
        local.write_json(
            receipts / f"{name}.json",
            {
                "version": 1,
                "host": name,
                "runtime_version": f"1.17.0+t{version}",
                **({"ended_ms": 1} if ended else {}),
            },
        )
    local.write_json(
        receipts / f"0-{'a' * 32}.json",
        {"version": 1, "host": "exited-host", "runtime_version": f"1.17.0+t{one}"},
    )
    for name, failed in [("follower", False), ("stuck-follower", True)]:
        local.write_json(
            receipts / f"{name}.json",
            {
                "version": 1,
                "host": name,
                "runtime_version": f"1.17.0+t{one}",
                "follows_active": True,
                **({"update_failed": True} if failed else {}),
            },
        )
    capsys.readouterr()
    local.install(layout, two, True, False)
    status = json.loads(capsys.readouterr().out)
    assert status["active_version"] == f"1.17.0+t{two}"
    assert status["reconnect_hosts"] == ["codex", "stuck-follower"]
    assert status["dogfood_file_exists"]
    assert status["dogfood"]["dogfood"] == f"{two}@{two[:7]}"
    assert launcher.read_bytes() != first_launcher
    assert local.collect_slots(layout, True) == []  # active and immediate rollback are pinned
    backup = layout.control / status["rollback"]["directory"]
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    assert (backup / "data/settings.json").is_file()
    assert not (backup / "data/state.db-wal").exists()
    with closing(sqlite3.connect(backup / "data/state.db")) as saved:
        assert saved.execute("SELECT * FROM sessions").fetchall() == [(1,)]
    assert not (backup / "data/locks").exists()
    assert not (backup / "data/connections").exists()

    with db:
        db.execute("INSERT INTO sessions VALUES (2)")
    local.rollback(layout, False)
    assert local.active_version(layout) == f"1.17.0+t{one}"
    assert (layout.app / "Contents/build").read_text() == one
    assert launcher.read_bytes() == first_launcher
    assert db.execute("SELECT * FROM sessions").fetchall() == [(1,), (2,)]
    assert not (layout.app_data / "dogfood.json").exists()
    assert desktop == [layout.app, layout.app, layout.app]
    db.close()


def test_rollback_recovers_after_pointer_switch_without_candidate(
    example: tuple[local.Layout, str, str], desktop: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, one, two = example
    local.install(layout, one, False, False)
    real_switch = local.switch_bundle

    def interrupted(staged: Path, installed: Path) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(local, "switch_bundle", interrupted)
    with pytest.raises(KeyboardInterrupt):
        local.install(layout, two, True, False)
    assert local.active_version(layout) == f"1.17.0+t{two}"
    record = local.recovery(layout)
    assert record and record["phase"] == "switching"
    (layout.app / "Contents/MacOS/agentnave-tray").unlink()  # queued app cannot start
    monkeypatch.setattr(local, "switch_bundle", real_switch)
    local.rollback(layout, False)
    assert local.active_version(layout) == f"1.17.0+t{one}"
    assert (layout.app / "Contents/build").read_text() == one
    assert not layout.journal.exists()


def test_schema_gate_and_copy_rollback_with_new_sessions(
    example: tuple[local.Layout, str, str], desktop: list[Path]
) -> None:
    layout, _, two = example
    changed = commit(layout.repo, local.SCHEMA_FILES[0], "sqlite schema change")
    git(layout.repo, "update-ref", "refs/remotes/origin/main", changed)
    local.install(layout, changed, False, False)
    with pytest.raises(local.InstallError, match=r"sqlite3 \.backup"):
        local.plan(layout, two, True)
    assert local.plan(layout, two, False) == (two, [local.SCHEMA_FILES[0]])

    copied = replace(
        layout,
        app=layout.app.with_name("Isolated.app"),
        data=layout.data.parent / "isolated data",
        app_data=layout.app_data.parent / "isolated app data",
    )
    copied.data.mkdir()
    with closing(sqlite3.connect(copied.data / "state.db")) as db, db:
        db.execute("CREATE TABLE sessions (id INTEGER)")
        db.execute("INSERT INTO sessions VALUES (1)")
    local.install(copied, two, False, False)
    local.install(copied, changed, True, False)
    session = copied.data / "new-session.json"
    session.write_text("new")
    with pytest.raises(local.InstallError, match="new-session.json"):
        local.rollback(copied, False)
    assert session.read_text() == "new"
    session.unlink()
    local.rollback(copied, False)
    assert local.active_version(copied) == f"1.17.0+t{two}"


def test_unmerged_live_and_embedded_terminal_are_rejected(
    example: tuple[local.Layout, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, _, two = example
    unmerged = commit(layout.repo, "release", "unmerged build")
    with pytest.raises(local.InstallError, match="仅接受已合入 origin/main"):
        local.install(layout, unmerged, False, True)
    assert not layout.app_data.exists()
    monkeypatch.setenv("AGENTNAVE_TRAY_TERMINAL", "1")
    with pytest.raises(local.InstallError, match="托盘内嵌终端"):
        local.install(layout, two, False, False)
    assert not layout.app_data.exists()
    monkeypatch.delenv("AGENTNAVE_TRAY_TERMINAL")
    monkeypatch.setattr(local, "processes", lambda: {os.getppid(): (1, "/App/agentnave-tray")})
    with pytest.raises(local.InstallError, match="托盘内嵌终端"):
        local.plan(layout, two, False)
    monkeypatch.setattr(local, "processes", dict)

    live = layout.data / "live/connection.json"
    live.parent.mkdir(parents=True)
    live.write_text('{"version":2,"conversations":{"running":{}}}')
    with pytest.raises(local.InstallError, match="正在运行"):
        local.plan(layout, two, False)
    stale = time.time() - 60
    os.utime(live, (stale, stale))
    (layout.repo / "uncommitted").touch()
    assert local.plan(layout, two, False) == (two, [])


def test_cleanup_keeps_slots_until_the_relay_releases_its_lease(
    example: tuple[local.Layout, str, str], desktop: list[Path]
) -> None:
    from agentnave.service_lease import hold

    layout, one, two = example
    local.install(layout, one, False, False)
    local.install(layout, two, False, False)
    local.rollback(layout, False)
    retired = f"1.17.0+t{two}"
    root = layout.service / retired
    lease = layout.service / ".leases" / f"{retired}.lock"
    inode = lease.stat().st_ino
    with hold(root / "tools/agentnave"):
        assert local.collect_slots(layout, False) == []
        assert root.is_dir()
    assert local.collect_slots(layout, True) == [retired]
    assert root.is_dir()
    assert local.collect_slots(layout, False) == [retired]
    assert not root.exists()
    assert lease.stat().st_ino == inode


@pytest.mark.parametrize("old_install", ["app", "service", "both"])
def test_existing_install_requires_known_schema_baseline(
    example: tuple[local.Layout, str, str],
    old_install: str,
) -> None:
    layout, one, two = example
    if old_install in ("app", "both"):
        layout.app.parent.mkdir()
        fake_bundle(layout.app.parent, one, None).rename(layout.app)
    if old_install in ("service", "both"):
        local.write_json(layout.service / "active.json", {"version": "1.17.0", "bin": "/old"})
        local.write_json(
            layout.control / "current.json", {"install_version": "1.17.0+tstale", "commit": two}
        )
    with pytest.raises(local.InstallError, match="git fetch --tags"):
        local.plan(layout, two, True)
    assert local.plan(layout, two, False) == (two, ["旧安装的 SQLite schema 基线未知"])
    git(layout.repo, "tag", "v1.17.0", one)
    assert local.plan(layout, two, True) == (two, [])


@pytest.mark.parametrize("file", ["apps/tray/src/usage/db.rs", "apps/tray/src/isolated/store.rs"])
def test_tray_sqlite_changes_block_only_trials_on_default_data_root(
    example: tuple[local.Layout, str, str],
    file: str,
) -> None:
    layout, _, two = example
    git(layout.repo, "tag", "v1.17.0", two)
    local.write_json(layout.service / "active.json", {"version": "1.17.0", "bin": "/old"})
    changed = commit(layout.repo, file, "new SQLite schema")
    git(layout.repo, "update-ref", "refs/remotes/origin/main", changed)
    with pytest.raises(local.InstallError, match=file):
        local.plan(layout, changed, True)
    assert local.plan(layout, changed, False) == (changed, [file])


@pytest.mark.parametrize("case", ["raised", "legacy-record", "unchanged"])
def test_merged_schema_upgrade_backs_up_and_refuses_rollback_to_raised_db_version(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    capsys: pytest.CaptureFixture[str],
    case: str,
) -> None:
    layout, one, _ = example
    layout.data.mkdir()
    with closing(sqlite3.connect(layout.data / "agentnave.db")) as db, db:
        db.execute("CREATE TABLE sessions (id INTEGER)")
    local.install(layout, one, False, False)
    changed = commit(layout.repo, local.SCHEMA_FILES[0], "sqlite schema change")
    git(layout.repo, "update-ref", "refs/remotes/origin/main", changed)
    capsys.readouterr()
    local.install(layout, changed, False, False)
    assert "数据库相关变化" in capsys.readouterr().err
    record = json.loads(layout.journal.read_text())
    assert record["schema_changes"] == [local.SCHEMA_FILES[0]]
    assert record["db_versions"] == {"agentnave.db": 0}
    backup = layout.control / record["directory"] / "data"
    assert (backup / "agentnave.db").is_file()
    if case == "unchanged":
        local.rollback(layout, False)
        assert local.active_version(layout) == f"1.17.0+t{one}"
        assert (layout.app / "Contents/build").read_text() == one
        assert not layout.journal.exists()
        return
    if case == "legacy-record":
        del record["db_versions"]
        local.write_json(layout.journal, record)
    with closing(sqlite3.connect(layout.data / "agentnave.db")) as db, db:
        db.execute("PRAGMA user_version = 6")
    journal = layout.journal.read_bytes()
    with pytest.raises(local.InstallError, match=r"agentnave\.db \(0 -> 6\)") as blocked:
        local.rollback(layout, False)
    assert str(backup) in str(blocked.value)
    assert layout.journal.read_bytes() == journal
    assert local.active_version(layout) == f"1.17.0+t{changed}"
    assert (layout.app / "Contents/build").read_text() == changed


def test_copy_requires_all_three_paths_to_be_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    official_app = tmp_path / "Applications/AgentNave.app"
    monkeypatch.setattr(local, "APP_PATH", official_app)
    for name in ("AGENTNAVE_LOCAL_APP_PATH", "AGENTNAVE_LOCAL_APP_ID", "AGENTNAVE_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    formal = local.Layout.from_env()
    formal_launcher = formal.service / local.FIXED_LAUNCHER
    formal_launcher.parent.mkdir(parents=True)
    formal_launcher.write_text("existing formal launcher")
    copy = tmp_path / "studio-copy"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(copy))
    assert local.main(["install", "--ref", "origin/main"]) == 1
    assert "须一起使用默认路径" in capsys.readouterr().err
    assert formal_launcher.read_text() == "existing formal launcher"
    assert not formal.control.exists()

    sandbox_app = tmp_path / "check/AgentNave.app"
    monkeypatch.setenv("AGENTNAVE_LOCAL_APP_PATH", str(sandbox_app))
    with pytest.raises(local.InstallError, match="须一起使用默认路径"):
        local.Layout.from_env()
    monkeypatch.setenv("AGENTNAVE_LOCAL_APP_ID", "test.agentnave.sandbox")
    sandbox = local.Layout.from_env()
    assert (sandbox.app, sandbox.data) == (sandbox_app, copy)
    assert sandbox.app_data != formal.app_data
    sandbox.app_data.mkdir()
    sandbox.service.symlink_to(formal.service, target_is_directory=True)
    with pytest.raises(local.InstallError, match="须留在独立"):
        local.Layout.from_env()
    monkeypatch.delenv("AGENTNAVE_DATA_DIR")
    with pytest.raises(local.InstallError, match="须一起使用默认路径"):
        local.Layout.from_env()


def test_first_install_rollback_blocks_referenced_launcher(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, one, _ = example
    home = tmp_path / "host-home"
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    local.install(layout, one, False, False)
    launcher = layout.service / local.FIXED_LAUNCHER
    claude = home / ".claude.json"
    codex = home / ".codex/config.toml"
    local.write_json(claude, {"mcpServers": {"agentnave": {"command": str(launcher)}}})
    codex.parent.mkdir()
    codex.write_text(f"[mcp_servers.agentnave]\ncommand = '{launcher}'\n")
    before = {path: path.read_bytes() for path in (claude, codex, layout.journal, launcher)}
    with pytest.raises(local.InstallError, match="仍引用固定启动器") as blocked:
        local.rollback(layout, False)
    assert str(claude) in str(blocked.value)
    assert str(codex) in str(blocked.value)
    assert {path: path.read_bytes() for path in before} == before
    assert layout.app.exists()
    claude.unlink()
    codex.write_text(f"[mcp_servers.agentnave]\ncommand = '{launcher}-different'\n")
    local.rollback(layout, False)
    assert not launcher.exists()
    assert not layout.app.exists()
    assert codex.exists()


@pytest.mark.parametrize("damage", ["dist-info", "interpreter", "launcher"])
def test_rollback_rejects_an_incomplete_old_slot(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    damage: str,
) -> None:
    layout, one, two = example
    local.install(layout, one, False, False)
    local.install(layout, two, True, False)
    version = f"1.17.0+t{one}"
    environment = layout.service / version / "tools/agentnave"
    if damage == "dist-info":
        (
            environment / f"lib/python3.12/site-packages/agentnave-{version}.dist-info/METADATA"
        ).unlink()
    elif damage == "interpreter":
        script = environment / "bin/agentnave-mcp"
        script.write_text(f"#!{environment}/bin/missing-python\n")
    else:
        (environment / "bin/agentnave-mcp").chmod(0o644)
    active = layout.service / "active.json"
    installed_app = layout.app / "Contents/build"
    before = {path: path.read_bytes() for path in (layout.journal, active, installed_app)}
    with pytest.raises(local.InstallError, match="原服务槽位不完整"):
        local.rollback(layout, False)
    assert {path: path.read_bytes() for path in before} == before


def test_cleanup_removes_only_expired_unreferenced_backups(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout, one, two = example
    monkeypatch.setattr(local.Layout, "from_env", staticmethod(lambda: layout))
    local.install(layout, one, False, False)
    old = local.recovery(layout)
    assert old
    local.install(layout, two, True, False)
    current = local.recovery(layout)
    assert current
    orphan = layout.control / old["directory"]
    pinned = layout.control / current["directory"]
    recent = layout.control / "backup-recent"
    recent.mkdir()
    expiration = time.time() - local.BACKUP_GRACE - 60
    for path in (orphan, pinned):
        os.utime(path, (expiration, expiration))
    capsys.readouterr()
    assert local.main(["cleanup", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["backups"] == [orphan.name]
    assert orphan.exists()
    assert local.main(["cleanup"]) == 0
    assert json.loads(capsys.readouterr().out)["backups"] == [orphan.name]
    assert not orphan.exists()
    assert pinned.exists() and recent.exists()


def backups_at(
    layout: local.Layout,
    monkeypatch: pytest.MonkeyPatch,
    ages: dict[str, float],
    pinned: str | None,
) -> None:
    """Create backup directories `ages` seconds old, with `pinned` as the rollback point."""
    layout.control.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for name, age in ages.items():
        (layout.control / name).mkdir()
        os.utime(layout.control / name, (now - age, now - age))
    record = {"directory": pinned} if pinned else None

    def recovery(layout: local.Layout) -> dict[str, str] | None:
        return record

    monkeypatch.setattr(local, "recovery", recovery)


def test_collect_backups_keeps_the_rollback_point_and_the_newest_other_backup(
    example: tuple[local.Layout, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, _, _ = example
    day = 24 * 60 * 60
    backups_at(
        layout,
        monkeypatch,
        # The pinned point is the oldest and expired; the others are all within the grace.
        {"backup-pinned": 30 * day, "backup-a": 3 * day, "backup-b": 2 * day, "backup-c": day},
        "backup-pinned",
    )
    (layout.control / "unrelated").mkdir()
    (layout.control / "backup-Upper").mkdir()
    (layout.control / "backup-link").symlink_to(layout.control / "backup-a")
    (layout.control / "backup-file").write_text("")
    before = sorted(path.name for path in layout.control.iterdir())

    assert local.collect_backups(layout, True) == ["backup-a", "backup-b"]
    assert sorted(path.name for path in layout.control.iterdir()) == before
    assert local.collect_backups(layout, False) == ["backup-a", "backup-b"]
    assert sorted(path.name for path in layout.control.iterdir()) == sorted(
        set(before) - {"backup-a", "backup-b"}
    )
    assert (layout.control / "backup-link").is_symlink()


@pytest.mark.parametrize(
    ("pinned", "ages", "removed"),
    [
        (None, {"backup-a": 60, "backup-b": 30}, []),
        ("backup-a", {"backup-a": 60, "backup-b": 30}, []),
        (None, {"backup-a": 90, "backup-b": 60, "backup-c": 30}, ["backup-a"]),
        # Equal mtimes: the name decides, so the same backups always stay.
        (None, {"backup-a": 60, "backup-b": 60, "backup-c": 60}, ["backup-a"]),
        # Expired backups go even with room left.
        (None, {"backup-a": local.BACKUP_GRACE + 60}, ["backup-a"]),
    ],
)
def test_collect_backups_limit(
    example: tuple[local.Layout, str, str],
    monkeypatch: pytest.MonkeyPatch,
    pinned: str | None,
    ages: dict[str, float],
    removed: list[str],
) -> None:
    layout, _, _ = example
    monkeypatch.setattr(local.time, "time", lambda: 2_000_000_000.0)
    backups_at(layout, monkeypatch, ages, pinned)
    assert local.collect_backups(layout, False) == removed
    assert sorted(path.name for path in layout.control.iterdir()) == sorted(
        set(ages) - set(removed)
    )


def test_install_retires_unused_slots_and_surplus_backups(
    example: tuple[local.Layout, str, str], desktop: list[Path]
) -> None:
    layout, one, two = example
    local.install(layout, one, False, False)
    first = local.recovery(layout)
    local.install(layout, two, False, False)
    second = local.recovery(layout)
    assert first and second
    # Two backups in all: the new rollback point and the one before it.
    assert (layout.control / first["directory"]).is_dir()
    assert (layout.service / f"1.17.0+t{one}").is_dir()  # the rollback target stays
    three = commit(layout.repo, "release", "build three")
    git(layout.repo, "update-ref", "refs/remotes/origin/main", three)
    local.install(layout, three, False, False)
    third = local.recovery(layout)
    assert third and third["before_version"] == f"1.17.0+t{two}"
    assert not (layout.service / f"1.17.0+t{one}").exists()
    assert (layout.service / f"1.17.0+t{two}").is_dir()
    assert sorted(path.name for path in layout.control.glob("backup-*")) == sorted(
        [second["directory"], third["directory"]]
    )


def test_install_succeeds_when_cleanup_fails(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout, one, two = example
    local.install(layout, one, False, False)

    def broken(layout: local.Layout, dry_run: bool, **_kwargs: object) -> list[str]:
        raise OSError("disk hiccup")

    monkeypatch.setattr(local, "collect_backups", broken)
    capsys.readouterr()
    local.install(layout, two, False, False)
    captured = capsys.readouterr()
    assert "disk hiccup" in captured.err
    assert json.loads(captured.out)["active_version"] == f"1.17.0+t{two}"
    record = local.recovery(layout)
    assert record and record["phase"] == "installed"


def test_rollback_launcher_guard_checks_named_accounts_project_and_old_app_without_launcher(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout, one, _ = example
    home = tmp_path / "host-home"
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    # Existing App without any prior fixed launcher must still trigger the guard on rollback.
    local.git(layout, "tag", "v1.17.0", one)
    (layout.app / "Contents").mkdir(parents=True)
    (layout.app / "Contents/Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": layout.app_id,
                "CFBundleShortVersionString": "1.17.0",
            }
        )
    )
    project = tmp_path / "project-dir"
    (project / ".git").mkdir(parents=True)
    sub = project / "nested"
    sub.mkdir()
    monkeypatch.chdir(sub)
    named = tmp_path / "claude-personal"
    local.write_json(
        layout.data / "accounts.json",
        {"version": 1, "accounts": [{"id": "p", "provider": "claude", "dir": str(named)}]},
    )
    local.install(layout, one, False, False)
    launcher = layout.service / local.FIXED_LAUNCHER
    named_cfg = named / ".claude.json"
    proj_codex = project / ".codex/config.toml"
    local.write_json(named_cfg, {"mcpServers": {"agentnave": {"command": str(launcher)}}})
    proj_codex.parent.mkdir()
    proj_codex.write_text(f"[mcp_servers.agentnave]\ncommand = '{launcher}'\n")
    with pytest.raises(local.InstallError, match="仍引用固定启动器") as blocked:
        local.rollback(layout, False)
    assert str(named_cfg) in str(blocked.value)
    assert str(proj_codex) in str(blocked.value)
    named_cfg.unlink()
    proj_codex.unlink()
    local.rollback(layout, False)
    assert not launcher.exists()


def test_empty_active_version_fails_closed_for_schema_baseline(
    example: tuple[local.Layout, str, str],
) -> None:
    layout, _, _ = example
    local.write_json(layout.service / "active.json", {"version": ""})
    assert local.schema_baselines(layout) is None


@pytest.mark.parametrize("payload", [b"short", b"not-a-sqlite-db!" * 8])
def test_corrupted_legacy_backup_db_refuses_rollback(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    payload: bytes,
) -> None:
    layout, one, two = example
    layout.data.mkdir()
    with closing(sqlite3.connect(layout.data / "agentnave.db")) as db, db:
        db.execute("CREATE TABLE sessions (id INTEGER)")
    local.install(layout, one, False, False)
    local.install(layout, two, False, False)
    record = json.loads(layout.journal.read_text())
    del record["db_versions"]
    local.write_json(layout.journal, record)
    (layout.control / record["directory"] / "data/agentnave.db").write_bytes(payload)
    journal = layout.journal.read_bytes()
    with pytest.raises(ValueError, match="SQLite 数据库文件头无效"):
        local.rollback(layout, False)
    assert layout.journal.read_bytes() == journal
    assert local.active_version(layout) == f"1.17.0+t{two}"


def test_script_entrypoint_works_with_python_safe_path(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONSAFEPATH": "1"}
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        (sys.executable, str(Path(local.__file__).resolve()), "--help"),
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "install" in result.stdout


def test_install_and_rollback_handle_cleanly_closed_wal_database(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
) -> None:
    layout, one, _ = example
    layout.data.mkdir()
    usage = layout.data / "usage.db"
    with closing(sqlite3.connect(usage)) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA user_version = 3")
        db.execute("CREATE TABLE metrics (value INTEGER)")
        db.execute("INSERT INTO metrics VALUES (42)")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for sidecar in ("-shm", "-wal"):
        (layout.data / f"usage.db{sidecar}").unlink(missing_ok=True)
    before = usage.read_bytes()
    local.install(layout, one, False, False)
    record = json.loads(layout.journal.read_text())
    assert record["db_versions"] == {"usage.db": 3}
    assert usage.read_bytes() == before
    backup = layout.control / record["directory"] / "data/usage.db"
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("SELECT value FROM metrics").fetchall() == [(42,)]
    for sidecar in ("-shm", "-wal"):
        (layout.data / f"usage.db{sidecar}").unlink(missing_ok=True)
    local.rollback(layout, False)
    assert not layout.journal.exists()


def test_copy_database_does_not_create_missing_source(tmp_path: Path) -> None:
    missing = tmp_path / "vanished.db"
    target = tmp_path / "copy.db"
    with pytest.raises(subprocess.CalledProcessError):
        local_data.copy_database(missing, target)
    assert not missing.exists()
    assert not target.exists()


def test_dogfood_allows_unmerged_commit_with_schema_and_entry_guards(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout, one, _ = example
    local.install(layout, one, False, False)
    trial = commit(layout.repo, "release", "unmerged dogfood build")
    with pytest.raises(local.InstallError, match="仅接受已合入 origin/main"):
        local.plan(layout, trial, False)
    capsys.readouterr()
    local.install(layout, trial, True, True)
    preview = json.loads(capsys.readouterr().out)
    assert preview == {
        "commit": trial,
        "build_id": f"t{trial}",
        "dogfood": f"{trial}@{trial[:7]}",
        "schema_changes": [],
        "reuse_backup": None,
    }
    local.install(layout, trial, True, False)
    assert local.active_version(layout) == f"1.17.0+t{trial}"
    assert json.loads((layout.app_data / "dogfood.json").read_text())["dogfood"] == (
        f"{trial}@{trial[:7]}"
    )
    local.rollback(layout, False)
    assert local.active_version(layout) == f"1.17.0+t{one}"
    assert not (layout.app_data / "dogfood.json").exists()

    schema_trial = commit(layout.repo, local.SCHEMA_FILES[0], "unmerged schema change")
    with pytest.raises(local.InstallError, match=local.SCHEMA_FILES[0]):
        local.plan(layout, schema_trial, True)

    git(layout.repo, "rm", "-q", "apps/tray/src/update/local.rs")
    git(layout.repo, "commit", "-qm", "drop local installer entry")
    missing_entry = git(layout.repo, "rev-parse", "HEAD")
    with pytest.raises(local.InstallError, match="尚未包含本机安装入口"):
        local.plan(layout, missing_entry, True)


def tree(root: Path) -> dict[str, tuple[bytes, float]]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime)
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def formal_then_trial(
    layout: local.Layout, formal: str
) -> tuple[str, Path, dict[str, tuple[bytes, float]]]:
    layout.data.mkdir(exist_ok=True)
    with closing(sqlite3.connect(layout.data / "agentnave.db")) as db, db:
        db.execute("CREATE TABLE sessions (id INTEGER)")
        db.execute("INSERT INTO sessions VALUES (1)")
    local.install(layout, formal, False, False)
    trial = commit(layout.repo, "release", "first trial")
    local.install(layout, trial, True, False)
    record = local.recovery(layout)
    assert record and record["before_version"] == f"1.17.0+t{formal}"
    backup = layout.control / record["directory"]
    return trial, backup, tree(backup)


def test_consecutive_trials_keep_the_formal_recovery_point(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout, one, _ = example
    first, backup, saved = formal_then_trial(layout, one)
    launcher = layout.service / local.FIXED_LAUNCHER
    record = json.loads(layout.journal.read_text())
    del record["db_versions"]  # A record written by the previous installer.
    local.write_json(layout.journal, record)
    backups = sorted(layout.control.glob("backup-*"))
    journal = layout.journal.read_bytes()

    capsys.readouterr()
    local.install(layout, one, True, True)  # Same commit as the formal build, as a trial.
    assert json.loads(capsys.readouterr().out)["reuse_backup"] == backup.name
    assert layout.journal.read_bytes() == journal
    opened = len(desktop)
    for ref in (one, commit(layout.repo, "release", "second trial")):
        local.install(layout, ref, True, False)
        assert len(desktop) == (opened := opened + 1)
        status = local.recovery(layout)
        assert status and status["directory"] == backup.name
        assert status["before_version"] == f"1.17.0+t{one}"
        assert status["target"]["dogfood"] == f"{ref}@{ref[:7]}"
        assert "db_versions" not in status
    # Installing the second trial retired the first trial's slot; the formal one stays pinned.
    assert not (layout.service / f"1.17.0+t{first}").exists()
    assert (layout.service / f"1.17.0+t{one}").is_dir()
    assert sorted(layout.control.glob("backup-*")) == backups
    assert tree(backup) == saved
    monkeypatch.setattr(local.Layout, "from_env", staticmethod(lambda: layout))
    expiration = time.time() - local.BACKUP_GRACE - 60
    for path in backups:
        os.utime(path, (expiration, expiration))
    capsys.readouterr()
    assert local.main(["cleanup"]) == 0
    cleaned = json.loads(capsys.readouterr().out)
    assert cleaned["removed"] == []
    assert backup.name not in cleaned["backups"]
    assert tree(backup) == saved

    local.rollback(layout, False)
    assert local.active_version(layout) == f"1.17.0+t{one}"
    assert (layout.app / "Contents/build").read_text() == one
    assert json.loads((layout.control / "current.json").read_text())["dogfood"] is None
    assert not (layout.app_data / "dogfood.json").exists()
    assert launcher.read_text() == (backup / "control/service" / local.FIXED_LAUNCHER).read_text()
    assert not layout.journal.exists()


@pytest.mark.parametrize("schema", [False, True])
def test_trial_goes_straight_to_a_merged_build_and_rolls_back_to_the_old_formal(
    example: tuple[local.Layout, str, str], desktop: list[Path], schema: bool
) -> None:
    layout, one, _ = example
    _, backup, saved = formal_then_trial(layout, one)
    with closing(sqlite3.connect(layout.data / "agentnave.db")) as db, db:
        db.execute("INSERT INTO sessions VALUES (2)")  # Written during the trial.
    name = local.SCHEMA_FILES[0] if schema else "release"
    merged = commit(layout.repo, name, "merged build")
    git(layout.repo, "update-ref", "refs/remotes/origin/main", merged)
    backups = sorted(layout.control.glob("backup-*"))
    opened = len(desktop)
    local.install(layout, merged, False, False)
    assert len(desktop) == opened + 1
    record = local.recovery(layout)
    assert record and record["target"]["dogfood"] is None
    assert record["before_version"] == f"1.17.0+t{one}"
    assert not (layout.app_data / "dogfood.json").exists()
    assert tree(backup) == saved
    if schema:
        assert record["schema_changes"] == [local.SCHEMA_FILES[0]]
        point = layout.control / record["directory"]
        # KEEP_BACKUPS: the new point plus the newest older backup, the one taken before the trials.
        assert len(backups) == 2
        assert sorted(layout.control.glob("backup-*")) == sorted([backup, point])
        assert (point / "AgentNave.app/Contents/build").read_text() == one
        assert {k: v[0] for k, v in tree(point / "control").items()} == {
            k.removeprefix("control/"): v[0] for k, v in saved.items() if k.startswith("control/")
        }
        with closing(sqlite3.connect(point / "data/agentnave.db")) as db:
            assert db.execute("SELECT id FROM sessions").fetchall() == [(1,), (2,)]
        assert record.get("db_versions") == {"agentnave.db": 0}
    else:
        assert record["directory"] == backup.name
        assert sorted(layout.control.glob("backup-*")) == backups
    local.rollback(layout, False)
    assert local.active_version(layout) == f"1.17.0+t{one}"
    assert (layout.app / "Contents/build").read_text() == one
    assert json.loads((layout.control / "current.json").read_text())["commit"] == one
    assert not (layout.app_data / "dogfood.json").exists()
    assert tree(backup) == saved


@pytest.mark.parametrize("legacy_record", [False, True])
def test_trial_to_formal_refresh_preserves_original_db_version_boundary_for_rollback(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    legacy_record: bool,
) -> None:
    layout, one, _ = example
    layout.data.mkdir(exist_ok=True)
    with closing(sqlite3.connect(layout.data / "agentnave.db")) as db, db:
        db.execute("PRAGMA user_version = 1")
    formal_then_trial(layout, one)
    if legacy_record:
        record = json.loads(layout.journal.read_text())
        del record["db_versions"]
        local.write_json(layout.journal, record)
    # Simulate a trial (e.g. on an isolated rehearsal data root) raising SQLite user_version.
    with closing(sqlite3.connect(layout.data / "agentnave.db")) as db, db:
        db.execute("PRAGMA user_version = 2")
    merged = commit(layout.repo, local.SCHEMA_FILES[0], "merged build with schema change")
    git(layout.repo, "update-ref", "refs/remotes/origin/main", merged)

    local.install(layout, merged, False, False)
    record = local.recovery(layout)
    assert record and record.get("db_versions") == {"agentnave.db": 1}
    with pytest.raises(local.InstallError, match=r"数据库版本已升高.*agentnave\.db \(1 -> 2\)"):
        local.rollback(layout, False)


@pytest.mark.parametrize("damage", ["missing", "target", "formal-target"])
def test_trial_marker_without_a_valid_recovery_record_stops_install(
    example: tuple[local.Layout, str, str], desktop: list[Path], damage: str
) -> None:
    layout, one, two = example
    formal_then_trial(layout, one)
    record = json.loads(layout.journal.read_text())
    if damage == "missing":
        layout.journal.unlink()
    elif damage == "target":
        local.write_json(layout.journal, {**record, "target": {"started_at": "x"}})
    else:
        local.write_json(
            layout.journal, {**record, "target": {**record["target"], "dogfood": None}}
        )
    backups = sorted(layout.control.glob("backup-*"))
    files = tree(layout.app_data)
    message = "损坏" if damage == "target" else "没有记录试跑前的恢复点"
    for dogfood, dry_run in ((True, True), (False, True), (True, False), (False, False)):
        with pytest.raises(local.InstallError, match=message):
            local.install(layout, two, dogfood, dry_run)
    assert sorted(layout.control.glob("backup-*")) == backups
    assert tree(layout.app_data) == files


@pytest.mark.parametrize("trial", [False, True])
def test_live_work_after_snapshot_aborts_before_publishing_and_allows_retry(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    trial: bool,
) -> None:
    layout, one, _ = example
    if trial:
        current, _, _ = formal_then_trial(layout, one)
    else:
        local.install(layout, one, False, False)
        current = one
    merged = commit(layout.repo, local.SCHEMA_FILES[0], "merged schema change")
    git(layout.repo, "update-ref", "refs/remotes/origin/main", merged)
    journal = layout.journal.read_bytes()
    backups = {path: tree(path) for path in layout.control.glob("backup-*")}
    desktop.clear()
    live = layout.data / "live/task.json"

    def snapshot_then_start_work(root: Path, target: Path) -> None:
        local_data.snapshot_data(root, target)
        local.write_json(live, {})

    def stop_running_app(layout: local.Layout) -> bool:
        return layout.app.exists()

    with monkeypatch.context() as patch:
        patch.setattr(local, "stop_app", stop_running_app)
        patch.setattr(local, "snapshot_data", snapshot_then_start_work)
        with pytest.raises(local.InstallError, match="正在运行的任务"):
            local.install(layout, merged, False, False)

    assert layout.journal.read_bytes() == journal
    assert {path: tree(path) for path in layout.control.glob("backup-*")} == backups
    assert local.active_version(layout) == f"1.17.0+t{current}"
    assert (layout.app / "Contents/build").read_text() == current
    assert desktop == [layout.app]

    (layout.data / "new-session.json").write_text("new")
    live.unlink()
    local.install(layout, merged, False, True)
    local.install(layout, merged, False, False)
    record = local.recovery(layout)
    assert record and record["phase"] == "installed" and record["target"]["commit"] == merged
    assert record["schema_changes"] == [local.SCHEMA_FILES[0]]
    assert (layout.control / record["directory"] / "data/new-session.json").read_text() == "new"


def test_interrupted_trial_switch_keeps_the_formal_recovery_point(
    example: tuple[local.Layout, str, str], desktop: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    layout, one, _ = example
    first, backup, saved = formal_then_trial(layout, one)
    second = commit(layout.repo, "release", "second trial")
    journal = layout.journal.read_bytes()
    real_write = local.write_json

    def interrupted_publish(path: Path, value: object) -> None:
        if path == layout.journal:
            raise KeyboardInterrupt
        real_write(path, value)

    monkeypatch.setattr(local, "write_json", interrupted_publish)
    opened = len(desktop)
    with pytest.raises(KeyboardInterrupt):
        local.install(layout, second, True, False)
    monkeypatch.setattr(local, "write_json", real_write)
    assert layout.journal.read_bytes() == journal
    assert local.active_version(layout) == f"1.17.0+t{first}"
    assert len(desktop) == opened  # The stub never stops a running App, so none reopens.
    assert tree(backup) == saved

    def interrupted_switch(staged: Path, installed: Path) -> None:
        raise KeyboardInterrupt

    real_switch = local.switch_bundle
    monkeypatch.setattr(local, "switch_bundle", interrupted_switch)
    with pytest.raises(KeyboardInterrupt):
        local.install(layout, second, True, False)
    record = local.recovery(layout)
    assert record and record["phase"] == "switching" and record["directory"] == backup.name
    with pytest.raises(local.InstallError, match="请先运行 rollback"):
        local.plan(layout, second, True)
    monkeypatch.setattr(local, "switch_bundle", real_switch)
    local.rollback(layout, False)
    assert local.active_version(layout) == f"1.17.0+t{one}"
    assert (layout.app / "Contents/build").read_text() == one
    assert tree(backup) == saved


@pytest.mark.parametrize("damage", ["app", "current", "backup-db", "slot"])
def test_unverified_trial_state_is_not_taken_as_a_recovery_point(
    example: tuple[local.Layout, str, str],
    desktop: list[Path],
    tmp_path: Path,
    damage: str,
) -> None:
    layout, one, two = example
    first, backup, _ = formal_then_trial(layout, one)
    if damage == "app":  # Replaced outside the installer by a formal build of the same commit.
        local.shutil.rmtree(layout.app)
        fake_bundle(tmp_path / "external", first, None).rename(layout.app)
    elif damage == "current":
        current = json.loads((layout.control / "current.json").read_text())
        local.write_json(layout.control / "current.json", {**current, "dogfood": None})
    elif damage == "backup-db":
        with closing(sqlite3.connect(backup / "data/agentnave.db")) as db, db:
            db.execute("PRAGMA user_version = 9")
    else:
        local.shutil.rmtree(layout.service / f"1.17.0+t{one}")
    backups = sorted(layout.control.glob("backup-*"))
    files = tree(layout.app_data)
    message = "原服务槽位不完整" if damage == "slot" else "不一致"
    for dry_run in (True, False):
        with pytest.raises(local.InstallError, match=message):
            local.install(layout, two, not dry_run, dry_run)
    assert sorted(layout.control.glob("backup-*")) == backups
    assert tree(layout.app_data) == files


def test_trial_to_formal_schema_refresh_keeps_expired_pre_trial_backup(
    example: tuple[local.Layout, str, str], desktop: list[Path]
) -> None:
    layout, one, _ = example
    _, pre_trial_backup, saved = formal_then_trial(layout, one)
    expired = time.time() - local.BACKUP_GRACE - 120
    os.utime(pre_trial_backup, (expired, expired))
    merged = commit(layout.repo, local.SCHEMA_FILES[0], "merged with schema")
    git(layout.repo, "update-ref", "refs/remotes/origin/main", merged)

    local.install(layout, merged, False, False)
    record = local.recovery(layout)
    assert record is not None
    refreshed = layout.control / record["directory"]
    assert refreshed != pre_trial_backup and refreshed.is_dir()
    assert pre_trial_backup.is_dir() and tree(pre_trial_backup) == saved


def test_collect_backups_and_slots_refuse_symlinked_support_dirs(
    example: tuple[local.Layout, str, str], tmp_path: Path
) -> None:
    layout, _, _ = example
    layout.app_data.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside-backups"
    outside.mkdir()
    victim = outside / "backup-victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("do not delete")
    layout.control.symlink_to(outside)

    with pytest.raises(local.InstallError, match="符号链接"):
        local.collect_backups(layout, False)
    assert (victim / "keep.txt").read_text() == "do not delete"

    outside_service = tmp_path / "outside-service"
    outside_service.mkdir()
    layout.service.symlink_to(outside_service)
    with pytest.raises(local.InstallError, match="符号链接"):
        local.collect_slots(layout, False)


def test_collect_backups_missing_recovery_dir_still_keeps_two_recent_backups(
    example: tuple[local.Layout, str, str],
) -> None:
    layout, _, _ = example
    layout.control.mkdir(parents=True, exist_ok=True)
    local.write_json(
        layout.journal,
        {
            "directory": "backup-gone",
            "phase": "installed",
            "before_version": None,
            "target": {
                "commit": "a",
                "install_version": "1.17.0+ta",
                "dogfood": None,
                "started_at": "now",
            },
            "had_app": False,
            "data_root": str(layout.data),
            "schema_changes": [],
        },
    )
    now = time.time()
    for name, age in (("backup-old", 90), ("backup-mid", 60), ("backup-new", 30)):
        folder = layout.control / name
        folder.mkdir()
        os.utime(folder, (now - age, now - age))
    assert local.collect_backups(layout, False) == ["backup-old"]
    assert sorted(p.name for p in layout.control.glob("backup-*")) == ["backup-mid", "backup-new"]


def test_tidy_after_install_swallows_unexpected_value_error(
    example: tuple[local.Layout, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    layout, _, _ = example

    def broken(_layout: local.Layout, _dry_run: bool) -> list[str]:
        raise ValueError("unexpected")

    monkeypatch.setattr(local, "collect_slots", broken)
    local.tidy_after_install(layout)
    assert "unexpected" in capsys.readouterr().err


def test_from_env_cleanup_refuses_symlinked_app_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    support = home / "Library/Application Support"
    support.mkdir(parents=True)
    outside = tmp_path / "outside-app-data"
    victim = outside / "local-install/backup-old"
    victim.mkdir(parents=True)
    expired = time.time() - local.BACKUP_GRACE - 60
    os.utime(victim, (expired, expired))
    (support / local.APP_ID).symlink_to(outside)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AGENTNAVE_LOCAL_APP_PATH", raising=False)
    monkeypatch.delenv("AGENTNAVE_LOCAL_APP_ID", raising=False)
    monkeypatch.delenv("AGENTNAVE_DATA_DIR", raising=False)

    assert local.main(["cleanup", "--dry-run"]) == 1
    assert "符号链接" in capsys.readouterr().err
    assert victim.is_dir()


def _make_executable(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)


def test_require_build_tools_suggests_discovered_rustup_cargo_or_install_hint(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "path-bin"
    _make_executable(bin_dir / "npx")
    home = tmp_path / "home"

    # No cargo anywhere: generic install/PATH hint.
    with pytest.raises(local.InstallError, match="未找到 cargo.*rustup"):
        local.require_build_tools(str(bin_dir), home=home, system_dirs=())

    # Discovered under ~/.rustup/toolchains: prefers stable-* and prints concrete export command.
    nightly = home / ".rustup/toolchains/nightly-aarch64-apple-darwin/bin"
    stable = home / ".rustup/toolchains/stable-aarch64-apple-darwin/bin"
    _make_executable(nightly / "cargo")
    _make_executable(stable / "cargo")
    with pytest.raises(local.InstallError) as exc_info:
        local.require_build_tools(str(bin_dir), home=home, system_dirs=())
    message = str(exc_info.value)
    assert str(stable) in message
    assert f'export PATH={stable}:"$PATH"' in message

    # Both cargo and npx on PATH: succeeds; missing npx fails clearly.
    _make_executable(bin_dir / "cargo")
    local.require_build_tools(str(bin_dir), home=home, system_dirs=())

    cargo_only = tmp_path / "cargo-only"
    _make_executable(cargo_only / "cargo")
    with pytest.raises(local.InstallError, match="未找到 npx"):
        local.require_build_tools(str(cargo_only), home=home, system_dirs=())


@pytest.mark.parametrize("dry_run", [True, False])
def test_install_checks_cargo_before_building_including_dry_run(
    example: tuple[local.Layout, str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dry_run: bool,
) -> None:
    layout, _, two = example
    called = False

    def fail_if_called(*_args: object, **_kwargs: object) -> Path:
        nonlocal called
        called = True
        raise AssertionError("build_app must not run when cargo is missing")

    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    git_path = local.shutil.which("git")
    assert git_path is not None
    (empty_bin / "git").symlink_to(git_path)
    monkeypatch.setattr(local, "build_app", fail_if_called)
    monkeypatch.setenv("PATH", str(empty_bin))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with pytest.raises(local.InstallError, match="未找到 cargo"):
        local.install(layout, two, False, dry_run)
    assert not called
