from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import install_windows as win  # noqa: E402


def layout(tmp_path: Path) -> win.Layout:
    env = {"APPDATA": str(tmp_path / "roaming"), "LOCALAPPDATA": str(tmp_path / "local")}
    return win.Layout(env, tmp_path / "home", tmp_path / "repo")


def test_layout_names_the_tauri_folders(tmp_path: Path) -> None:
    paths = layout(tmp_path)
    assert paths.app_data == tmp_path / "roaming" / win.APP_ID
    assert paths.data == tmp_path / "home" / ".agentnave"
    assert paths.app == tmp_path / "local" / "AgentNave" / "agentnave-tray.exe"
    moved = win.Layout(
        {"APPDATA": "a", "LOCALAPPDATA": "b", "AGENTNAVE_DATA_DIR": str(tmp_path / "data")},
        tmp_path,
        tmp_path,
    )
    assert moved.data == tmp_path / "data"


def test_only_fresh_live_views_hold_the_install(tmp_path: Path) -> None:
    paths = layout(tmp_path)
    assert win.live_work(paths.data) == []
    live = paths.data / "live"
    live.mkdir(parents=True)
    (live / "fresh.json").write_text("{}")
    (live / "note.txt").write_text("")
    stale = live / "stale.json"
    stale.write_text("{}")
    old = time.time() - 600
    os.utime(stale, (old, old))
    assert win.live_work(paths.data) == ["fresh.json"]
    with pytest.raises(win.InstallError, match="fresh.json"):
        win.refuse_live_work(paths)


def test_the_build_carries_the_commit_and_no_trial_settings(tmp_path: Path) -> None:
    env = win.build_env(
        {
            "PATH": "p",
            "AGENTNAVE_DOGFOOD": "x",
            "TAURI_SIGNING_PRIVATE_KEY": "k",
            "TAURI_CONFIG": "{}",
        },
        "abc",
        tmp_path,
    )
    assert env == {"PATH": "p", "AGENTNAVE_BUILD_ID": "tabc", "CARGO_TARGET_DIR": str(tmp_path)}


def test_only_a_formal_build_of_the_commit_is_installed() -> None:
    assert (
        win.check_info({"install_version": "1.22.1+tabc", "dogfood": None}, "abc") == "1.22.1+tabc"
    )
    infos: tuple[dict[str, object], ...] = (
        {"install_version": "1.22.1", "dogfood": None},
        {"install_version": "1.22.1+tother", "dogfood": None},
        {"install_version": "1.22.1+tabc", "dogfood": "main@abc"},
    )
    for info in infos:
        with pytest.raises(win.InstallError):
            win.check_info(info, "abc")


def test_active_version_reads_the_manifest(tmp_path: Path) -> None:
    paths = layout(tmp_path)
    assert win.active_version(paths) is None
    service = paths.app_data / "service"
    service.mkdir(parents=True)
    (service / "active.json").write_text('{"version":"1.22.1+tabc","bin":"x"}')
    assert win.active_version(paths) == "1.22.1+tabc"
    (service / "active.json").write_text("[]")
    assert win.active_version(paths) is None


def test_it_refuses_other_systems(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win.os, "name", "posix")
    assert win.main(["install", "--ref", "main"]) == 1
