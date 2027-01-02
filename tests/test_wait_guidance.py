from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import pytest
from mcp import Client
from mcp_startup import client_after_startup

from agentnave import mcp_runtime, wait_guidance
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.process_info import read_process_executable


def _clear_claude_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS",
        "CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND",
        "DISABLE_MCP_TASK_BACKGROUND",
        "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS",
    ):
        monkeypatch.delenv(name, raising=False)


def _agy_bg_long() -> wait_guidance.AgyWaitConfig:
    return wait_guidance.AgyWaitConfig(background_always=True, long_timeout_ready=True)


def _agy_bg_short() -> wait_guidance.AgyWaitConfig:
    return wait_guidance.AgyWaitConfig(background_always=True, long_timeout_ready=False)


def _agy_bg_off() -> wait_guidance.AgyWaitConfig:
    return wait_guidance.AgyWaitConfig(background_always=False, long_timeout_ready=False)


def _watch_none(_host: str) -> bool:
    return False


def _watch_all(_host: str) -> bool:
    return True


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script")
def test_version_probe_withholds_the_worker_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_WORKER_AUTH", "sentinel-parent")
    cli = tmp_path / "cli"
    cli.write_text("#!/bin/sh\nenv\n")
    cli.chmod(0o755)
    seen = wait_guidance._read_cli_version(str(cli))  # pyright: ignore[reportPrivateUsage]
    assert seen is not None and "PATH=" in seen and "AGENTNAVE_WORKER_" not in seen


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable path")
def test_read_process_executable_returns_current_python() -> None:
    exe = read_process_executable(os.getpid())
    assert Path(exe).is_file()
    # Framework builds (python.org, Homebrew) re-exec into Python.app, so compare by name.
    assert Path(exe).name.lower().startswith("python")


def test_probe_watch_host_cli_agy_rules() -> None:
    # Chain: mcp_server -> python relay (30) -> sh launcher (20) -> agy (10)
    parents = {30: 20, 20: 10, 10: 1}
    exes = {
        30: "/opt/venv/bin/python3.12",
        20: "/bin/sh",
        10: "/Users/tim/.local/bin/agy",
    }
    argvs: dict[int, tuple[str, ...]] = {
        30: ("python3.12", "-P", "-c", "from agentnave.mcp_server import main"),
        20: ("/bin/sh", "/Users/tim/.agentnave/service/bin/agentnave-mcp"),
        10: ("agy",),
    }

    def parent(pid: int) -> int:
        return parents[pid]

    def executable(pid: int) -> str:
        return exes[pid]

    def argv(pid: int) -> tuple[str, ...]:
        return argvs[pid]

    # Interactive agy >= 1.5.14 (including multi-digit minor like 1.10.0) succeeds.
    assert wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "agy 1.5.14\n",
        platform="darwin",
    )
    assert wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "1.10.0\n",
        platform="linux",
    )

    # Older version or version failure returns False.
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "agy 1.5.13\n",
        platform="darwin",
    )
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: None,
        platform="darwin",
    )

    # Windows always returns False.
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "agy 1.5.14\n",
        platform="win32",
    )

    # Non-interactive flags (-p/--print/--prompt, including `=` form) and `acp` subcommand return False.
    for bad_argv in (
        ("agy", "-p", "hi"),
        ("agy", "-p=hi"),
        ("agy", "--print", "hi"),
        ("agy", "--print=true"),
        ("agy", "--prompt", "hi"),
        ("agy", "--prompt=hi"),
        ("agy", "acp"),
        ("agy", "--settings", "{}", "acp"),
        ("agy", "--subclient_type", "hub"),
        ("agy", "--subclient_type=hub"),
    ):
        argvs[10] = bad_argv
        assert not wait_guidance.probe_watch_host_cli(
            "antigravity",
            parent_pid=30,
            read_parent=parent,
            read_executable=executable,
            read_argv=argv,
            read_version=lambda _exe: "agy 1.5.14\n",
            platform="darwin",
        ), bad_argv

    # T3 Code starts agy as `agy acp ...`: allow_acp accepts it, other gates still apply.
    argvs[10] = ("agy", "acp", "--gemini-dir", "/t3/profile")
    for version, expected in (("1.5.16\n", True), ("1.5.13\n", False)):
        assert (
            wait_guidance.probe_watch_host_cli(
                "antigravity",
                parent_pid=30,
                read_parent=parent,
                read_executable=executable,
                read_argv=argv,
                read_version=lambda _exe, v=version: v,
                platform="darwin",
                allow_acp=True,
            )
            is expected
        )
    argvs[10] = ("agy", "acp", "-p", "hi")
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "1.5.16\n",
        platform="darwin",
        allow_acp=True,
    )

    # Antigravity.app (both language_server and any binary inside Antigravity.app) returns False.
    argvs[10] = ("language_server_macos_arm64", "--subclient_type", "hub")
    exes[10] = "/Applications/Antigravity.app/Contents/Resources/app/language_server_macos_arm64"
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "2.34.0\n",
        platform="darwin",
    )
    argvs[10] = ("agy",)
    exes[10] = "/Applications/Antigravity.app/Contents/MacOS/agy"
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "1.5.14\n",
        platform="darwin",
    )


def test_probe_watch_host_cli_antigravity_desktop_app_rules(tmp_path: Path) -> None:
    app_bundle = tmp_path / "Antigravity.app"
    ls_exe = app_bundle / "Contents" / "Resources" / "bin" / "language_server"
    app_exe = app_bundle / "Contents" / "MacOS" / "Antigravity"
    plist_path = app_bundle / "Contents" / "Info.plist"
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_path.write_bytes(
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<plist version="1.0"><dict>'
        b"<key>CFBundleShortVersionString</key><string>2.40.1</string>"
        b"</dict></plist>"
    )

    parents = {30: 20, 20: 10, 10: 5, 5: 1}
    exes = {
        30: "/usr/bin/python3",
        20: "/bin/zsh",
        10: str(ls_exe),
        5: str(app_exe),
    }
    argvs: dict[int, tuple[str, ...]] = {
        30: ("python3", "-m", "agentnave"),
        20: ("zsh", "-lc", "agentnave-mcp"),
        10: (
            str(ls_exe),
            "--standalone",
            "--override_ide_name",
            "antigravity",
            "--subclient_type",
            "hub",
        ),
        5: (str(app_exe),),
    }

    def parent(pid: int) -> int:
        return parents[pid]

    def executable(pid: int) -> str:
        return exes[pid]

    def argv(pid: int) -> tuple[str, ...]:
        return argvs[pid]

    # Real Info.plist version >= 2.40.1 on macOS passes both `--subclient_type hub` forms.
    assert wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        platform="darwin",
    )
    argvs[10] = (str(ls_exe), "--standalone", "--subclient_type=hub")
    assert wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        platform="darwin",
    )
    # T3 ACP probe must not accept desktop App.
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        platform="darwin",
        allow_acp=True,
    )
    # Non-macOS fails closed.
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        platform="linux",
    )
    # Missing `--subclient_type hub` fails closed.
    argvs[10] = (str(ls_exe), "--standalone")
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        platform="darwin",
    )
    argvs[10] = (str(ls_exe), "--standalone", "--subclient_type", "hub")
    # Different parent App bundle fails closed.
    exes[5] = "/Applications/Other.app/Contents/MacOS/Antigravity"
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        platform="darwin",
    )
    exes[5] = str(app_exe)
    # Different case in parent directory prefix must not match as the same bundle.
    case_parent = tmp_path.parent / tmp_path.name.upper()
    if case_parent != tmp_path:
        exes[5] = str(case_parent / "Antigravity.app" / "Contents" / "MacOS" / "Antigravity")
        assert not wait_guidance.probe_watch_host_cli(
            "antigravity",
            parent_pid=30,
            read_parent=parent,
            read_executable=executable,
            read_argv=argv,
            platform="darwin",
        )
        exes[5] = str(app_exe)
    # Older version < 2.40.1 fails closed.
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "2.39.9",
        platform="darwin",
    )
    # Truncated XML Info.plist must fail closed instead of raising ExpatError.
    plist_path.write_bytes(b'<?xml version="1.0"?><plist><dict><key>CFBundleShortVersionString')
    assert not wait_guidance.probe_watch_host_cli(
        "antigravity",
        parent_pid=30,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        platform="darwin",
    )


def test_read_agy_wait_config_falls_back_when_modified_after_host_start(tmp_path: Path) -> None:
    cfg_dir = tmp_path / ".gemini" / "config"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "mcp_config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agentnave": {
                        "timeoutSeconds": 1620,
                        "tools": {"wait": {"background": "always"}},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    mtime = cfg_file.stat().st_mtime
    env = {"HOME": str(tmp_path)}
    stale = wait_guidance.read_agy_wait_config(env, cwd=tmp_path, host_started_at=mtime - 10.0)
    assert stale == wait_guidance.AgyWaitConfig(background_always=True, long_timeout_ready=False)
    fresh = wait_guidance.read_agy_wait_config(env, cwd=tmp_path, host_started_at=mtime + 10.0)
    assert fresh == wait_guidance.AgyWaitConfig(background_always=True, long_timeout_ready=True)
    # Detected Antigravity host whose start time cannot be read must fail closed to 270s.
    unreadable_start = wait_guidance.read_agy_wait_config(
        env, cwd=tmp_path, host_state=lambda: (True, None)
    )
    assert unreadable_start == wait_guidance.AgyWaitConfig(
        background_always=True, long_timeout_ready=False
    )
    # Removing a higher-precedence workspace override updates its directory mtime and fails closed.
    workspace = tmp_path / "workspace"
    ws_dir = workspace / ".gemini"
    ws_dir.mkdir(parents=True)
    ws_cfg = ws_dir / "mcp_config.json"
    ws_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agentnave": {
                        "timeoutSeconds": 360,
                        "tools": {"wait": {"background": "always"}},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    started_before_delete = ws_dir.stat().st_mtime - 5.0
    ws_cfg.unlink()
    os.utime(ws_dir, (started_before_delete + 10.0, started_before_delete + 10.0))
    os.utime(cfg_file, (started_before_delete - 20.0, started_before_delete - 20.0))
    removed_override = wait_guidance.read_agy_wait_config(
        env, cwd=workspace, host_started_at=started_before_delete
    )
    assert removed_override == wait_guidance.AgyWaitConfig(
        background_always=True, long_timeout_ready=False
    )
    # Keeping the workspace config file but removing its `agentnave` entry also fails closed.
    ws_cfg.write_text(json.dumps({"mcpServers": {"other": {}}}), encoding="utf-8")
    os.utime(ws_cfg, (started_before_delete + 10.0, started_before_delete + 10.0))
    os.utime(ws_dir, (started_before_delete - 20.0, started_before_delete - 20.0))
    stripped_entry = wait_guidance.read_agy_wait_config(
        env, cwd=workspace, host_started_at=started_before_delete
    )
    assert stripped_entry == wait_guidance.AgyWaitConfig(
        background_always=True, long_timeout_ready=False
    )
    # Deleting the entire `.gemini` override directory updates the workspace root mtime and fails closed.
    ws_cfg.unlink()
    ws_dir.rmdir()
    os.utime(workspace, (started_before_delete + 10.0, started_before_delete + 10.0))
    removed_dir = wait_guidance.read_agy_wait_config(
        env, cwd=workspace, host_started_at=started_before_delete
    )
    assert removed_dir == wait_guidance.AgyWaitConfig(
        background_always=True, long_timeout_ready=False
    )


def test_probe_watch_host_cli_grok_rules_and_versioned_binary() -> None:
    parents = {20: 10, 10: 1}
    # Symlink target on macOS/Linux resolves to versioned binary name `grok-1.0.92`.
    exes = {
        20: "/Users/tim/.agentnave/service/bin/agentnave-mcp",
        10: "/Users/tim/.grok/bin/grok-1.0.92",
    }
    argvs: dict[int, tuple[str, ...]] = {
        20: ("agentnave-mcp",),
        10: ("grok",),
    }

    def parent(pid: int) -> int:
        return parents[pid]

    def executable(pid: int) -> str:
        return exes[pid]

    def argv(pid: int) -> tuple[str, ...]:
        return argvs[pid]

    assert wait_guidance.probe_watch_host_cli(
        "grok",
        parent_pid=20,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "grok 1.0.92 (b06756fd6256)\n",
        platform="darwin",
    )
    exes[10] = "/usr/local/bin/grok"
    assert wait_guidance.probe_watch_host_cli(
        "grok",
        parent_pid=20,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "grok 1.0.92 (b06756fd6256)\n",
        platform="linux",
    )
    # Below minimum version returns False.
    assert not wait_guidance.probe_watch_host_cli(
        "grok",
        parent_pid=20,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "grok 1.0.91 (abcdef)\n",
        platform="darwin",
    )
    # Headless flags return False.
    for bad_argv in (
        ("grok", "-p", "hi"),
        ("grok", "--print"),
        ("grok", "--prompt=hi"),
        ("grok", "--prompt-file", "/tmp/p.txt"),
        ("grok", "--prompt-file=/tmp/p.txt"),
        # T3 Code's Grok launch: non-interactive `agent` subcommand, cannot self-wake.
        ("grok", "agent", "--always-approve", "stdio"),
    ):
        argvs[10] = bad_argv
        assert not wait_guidance.probe_watch_host_cli(
            "grok",
            parent_pid=20,
            read_parent=parent,
            read_executable=executable,
            read_argv=argv,
            read_version=lambda _exe: "grok 1.0.92 (b06756fd6256)\n",
            platform="darwin",
        ), bad_argv
    # Unrelated binary name returns False.
    argvs[10] = ("grok-exporter",)
    exes[10] = "/usr/local/bin/grok-exporter"
    assert not wait_guidance.probe_watch_host_cli(
        "grok",
        parent_pid=20,
        read_parent=parent,
        read_executable=executable,
        read_argv=argv,
        read_version=lambda _exe: "grok 1.0.92\n",
        platform="darwin",
    )


def test_watch_host_cli_supported_is_cached_and_ignores_agentnave_host_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_probe(host_name: str, *, allow_acp: bool = False) -> bool:
        calls.append(host_name)
        return host_name == "grok"

    monkeypatch.setattr(wait_guidance, "_WATCH_HOST_CACHE", {})
    monkeypatch.setattr(wait_guidance, "probe_watch_host_cli", fake_probe)
    monkeypatch.setenv("AGENTNAVE_HOST", "antigravity")
    assert wait_guidance.watch_host_cli_supported("antigravity") is False
    assert wait_guidance.watch_host_cli_supported("antigravity") is False
    assert wait_guidance.watch_host_cli_supported("grok") is True
    assert wait_guidance.watch_host_cli_supported("grok") is True
    assert calls == ["antigravity", "grok"]


def test_claude_guidance_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_claude_env(monkeypatch)
    host = Host("claude", "env")

    # cli entrypoint with background enabled -> long wait.
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    assert wait_guidance.long_wait_enabled_for_host(host)
    assert (
        wait_guidance.build_wait_guidance(host, root=tmp_path, pid=1, started_at=10.0)
        == wait_guidance.CLAUDE_LONG_WAIT_NEXT
    )
    assert (
        wait_guidance.build_wait_guidance(host, root=tmp_path, pid=1, started_at=10.0, again=True)
        == wait_guidance.CLAUDE_LONG_WAIT_AGAIN
    )

    # Boundary: 1500000ms is not > 1500000 so long wait stays enabled; 1500001 and <=0 disable it.
    monkeypatch.setenv("CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "1500000")
    assert wait_guidance.long_wait_enabled_for_host(host)
    for var, value in (
        ("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1"),
        ("CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND", "true"),
        ("CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "0"),
        ("CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "-100"),
        ("CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "1500001"),
    ):
        _clear_claude_env(monkeypatch)
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
        monkeypatch.setenv(var, value)
        assert not wait_guidance.long_wait_enabled_for_host(host)
        next_text = wait_guidance.build_wait_guidance(host, root=tmp_path, pid=1, started_at=10.0)
        assert next_text == wait_guidance.CLAUDE_SHORT_WAIT_NEXT
        assert "wait_seconds=270" in next_text
        again_text = wait_guidance.build_wait_guidance(
            host, root=tmp_path, pid=1, started_at=10.0, again=True
        )
        assert again_text == wait_guidance.CLAUDE_SHORT_WAIT_AGAIN
        assert "wait_seconds=270" in again_text

    # Claude desktop outside Claude.app's own process chain uses generic foreground WAIT_NEXT.
    _clear_claude_env(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
    assert not wait_guidance.long_wait_enabled_for_host(host)
    assert (
        wait_guidance.build_wait_guidance(host, root=tmp_path, pid=1, started_at=10.0)
        == wait_guidance.WAIT_NEXT
    )

    # T3 mode keeps Claude long wait disabled even with cli entrypoint.
    _clear_claude_env(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    assert not wait_guidance.long_wait_enabled_for_host(host, t3_mode="main")
    assert not wait_guidance.long_wait_enabled_for_host(host, t3_mode="child")


DESKTOP = "/Applications/Claude.app/Contents"
DESKTOP_CLAUDE = (
    "/Users/me/Library/Application Support/Claude/claude-code-fixed/a/claude.app"
    "/Contents/MacOS/claude"
)


def _probe_claude(
    *chain: str,
    argv: tuple[str, ...] = (),
    version: str | None = "2.1.358",
    platform: str = "darwin",
) -> bool:
    """Probe with `chain` as the executables above the service, nearest first."""
    exes = dict(enumerate(chain, start=10))

    def parent(pid: int) -> int:
        return pid + 1 if pid + 1 in exes else 1

    def executable(pid: int) -> str:
        if pid not in exes:
            raise OSError("no such process")
        return exes[pid]

    return wait_guidance.probe_watch_host_cli(
        "claude",
        parent_pid=10,
        read_parent=parent,
        read_executable=executable,
        read_argv=lambda _pid: argv or ("claude", "--args-from-env"),
        read_version=lambda exe: version if exe == DESKTOP_CLAUDE else None,
        platform=platform,
    )


def test_claude_watch_needs_a_session_the_desktop_app_started() -> None:
    relay = "/opt/agentnave/bin/python3.12"
    helper, app = f"{DESKTOP}/Helpers/disclaimer", f"{DESKTOP}/MacOS/Claude"
    assert _probe_claude(relay, DESKTOP_CLAUDE, helper, app)
    assert _probe_claude(relay, DESKTOP_CLAUDE, app)

    # A `claude -p` or SDK run started from a desktop session's shell inherits its entrypoint.
    for nested in (
        (relay, DESKTOP_CLAUDE, "/bin/zsh", DESKTOP_CLAUDE, helper, app),
        (relay, DESKTOP_CLAUDE, DESKTOP_CLAUDE, helper, app),
        (relay, "/opt/homebrew/bin/node", "/bin/zsh", DESKTOP_CLAUDE, helper, app),
        (relay, "/opt/homebrew/bin/node", DESKTOP_CLAUDE, helper, app),
    ):
        assert not _probe_claude(*nested), nested
    assert not _probe_claude(relay, DESKTOP_CLAUDE, helper, "/Applications/T3 Code.app/x")
    assert not _probe_claude(
        relay, DESKTOP_CLAUDE, helper, "/Volumes/Other/Claude.app/Contents/MacOS/Claude"
    )
    assert not _probe_claude(relay, DESKTOP_CLAUDE)
    assert not _probe_claude(relay, DESKTOP_CLAUDE, helper, app, argv=("claude", "-p", "hi"))

    assert not _probe_claude(relay, DESKTOP_CLAUDE, helper, app, version=None)
    assert not _probe_claude(relay, DESKTOP_CLAUDE, helper, app, version="2.1.298")
    for platform in ("win32", "linux"):
        assert not _probe_claude(relay, DESKTOP_CLAUDE, helper, app, platform=platform)


def test_claude_desktop_watches_only_without_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host("claude", "env")

    def guidance(**options: Any) -> tuple[str, str]:
        shared: dict[str, Any] = {"watch_supported": _watch_all, **options}
        mode = {k: v for k, v in shared.items() if k != "again"}
        text = wait_guidance.build_wait_guidance(
            host, root=tmp_path, pid=1, started_at=10.0, boss_key="s-boss", **shared
        )
        return wait_guidance.wait_guidance_mode(host, **mode), text

    _clear_claude_env(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
    mode, text = guidance()
    assert mode == "watch:claude"
    assert "-I -m agentnave.inbox_watch" in text
    assert "Bash with run_in_background=true" in text
    # A background start that fails, or a watch that cannot run, keeps the foreground wait.
    assert "if the tool is rejected, fails, or cannot run in the background, fall back to" in text
    assert "on `watch_unavailable`, fall back to a blocking wait" in text
    assert guidance(again=True)[1].startswith("Still pending: reply to any new user message")

    # Declared: exactly the task guidance. Unverified process chain: the foreground wait.
    assert guidance(tasks=True) == ("task", wait_guidance.TASK_WAIT_NEXT)
    assert not wait_guidance.uses_background_watch(host, watch_supported=_watch_all, tasks=True)
    foreground = ("default", wait_guidance.WAIT_NEXT)
    assert guidance(watch_supported=_watch_none) == foreground
    assert guidance(t3_mode="child") == foreground

    for name, value in (
        ("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1"),
        ("CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND", "1"),
        ("DISABLE_MCP_TASK_BACKGROUND", "1"),
        ("CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "0"),
    ):
        with monkeypatch.context() as patch:
            patch.setenv(name, value)
            assert guidance() == foreground, name

    for entrypoint in ("sdk-cli", "sdk-py", "sdk-ts", "claude-vscode", "t3-code"):
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
        assert guidance() == foreground, entrypoint
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT")
    assert guidance() == foreground
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    assert guidance() == ("claude_long", wait_guidance.CLAUDE_LONG_WAIT_NEXT)


def test_claude_desktop_instructions_defer_to_the_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "orchestration.json").write_text('{"version": 1, "preset": "split"}')
    _clear_claude_env(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
    host = Host("claude", "env")
    plain = mcp_runtime.build_mcp_instructions(host, watch_supported=lambda _name: False)
    watched = mcp_runtime.build_mcp_instructions(host, watch_supported=_watch_all)
    assert watched == (
        f"{plain} When a receipt's `next` gives a background watch command, run that instead of "
        "calling wait."
    )


def test_mcp_tasks_guidance_separates_protocol_from_host_wakeup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_claude_env(monkeypatch)
    # Generic / non-Claude tasks host never promises Claude Code or an automatic new turn.
    for host in (Host(), Host("claude", "env")):
        next_text = wait_guidance.build_wait_guidance(
            host, root=tmp_path, pid=1, started_at=10.0, tasks=True
        )
        again_text = wait_guidance.build_wait_guidance(
            host, root=tmp_path, pid=1, started_at=10.0, again=True, tasks=True
        )
        assert next_text == wait_guidance.TASK_WAIT_NEXT
        assert again_text == wait_guidance.TASK_WAIT_AGAIN
        assert "Claude Code" not in next_text
        assert "starts a new turn" not in next_text
        assert "Claude Code" not in again_text
        assert "starts a new turn" not in again_text
        assert wait_guidance.CODEX_EXEC_HINT not in next_text
        assert wait_guidance.CODEX_EXEC_HINT not in again_text

    # Non-T3 Codex on MCP Tasks keeps task semantics and appends the shared conditional exec hint.
    codex = Host("codex", "env")
    codex_task_next = wait_guidance.build_wait_guidance(
        codex, root=tmp_path, pid=1, started_at=10.0, tasks=True
    )
    codex_task_again = wait_guidance.build_wait_guidance(
        codex, root=tmp_path, pid=1, started_at=10.0, again=True, tasks=True
    )
    assert codex_task_next == wait_guidance.CODEX_TASK_WAIT_NEXT
    assert codex_task_again == wait_guidance.CODEX_TASK_WAIT_AGAIN
    assert codex_task_again in wait_guidance.BLOCKING_WAIT_AGAIN
    assert wait_guidance.blocking_wait_again(f"{codex_task_again} {wait_guidance.GATHER_NOTE}")
    assert not wait_guidance.blocking_wait_again(codex_task_next)
    assert wait_guidance.CODEX_EXEC_HINT in codex_task_next
    assert wait_guidance.CODEX_EXEC_HINT in codex_task_again
    assert "omit ids and wait_seconds" in codex_task_again
    for text in (codex_task_next, codex_task_again):
        assert "MCP wait task" in text
        assert "Claude Code" not in text
        assert "starts a new turn" not in text
        assert "wait_seconds=300000" not in text
    for t3_main, t3_mode in ((True, "none"), (False, "main"), (False, "child")):
        assert (
            wait_guidance.build_wait_guidance(
                codex,
                root=tmp_path,
                pid=1,
                started_at=10.0,
                tasks=True,
                t3_main=t3_main,
                t3_mode=t3_mode,
            )
            == wait_guidance.TASK_WAIT_NEXT
        )
        assert (
            wait_guidance.build_wait_guidance(
                codex,
                root=tmp_path,
                pid=1,
                started_at=10.0,
                again=True,
                tasks=True,
                t3_main=t3_main,
                t3_mode=t3_mode,
            )
            == wait_guidance.TASK_WAIT_AGAIN
        )
    assert "new turn" not in wait_guidance.TASK_ALREADY_WAITING

    # Claude with task backgrounding disabled gets a brief foreground-safe hint.
    claude = Host("claude", "env")
    for var, value in (
        ("DISABLE_MCP_TASK_BACKGROUND", "1"),
        ("CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND", "1"),
        ("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1"),
        ("CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "0"),
    ):
        _clear_claude_env(monkeypatch)
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
        monkeypatch.setenv(var, value)
        next_text = wait_guidance.build_wait_guidance(
            claude, root=tmp_path, pid=1, started_at=10.0, tasks=True
        )
        again_text = wait_guidance.build_wait_guidance(
            claude, root=tmp_path, pid=1, started_at=10.0, again=True, tasks=True
        )
        assert next_text == wait_guidance.TASK_FOREGROUND_WAIT_NEXT
        assert again_text == wait_guidance.TASK_FOREGROUND_WAIT_AGAIN
        assert again_text in wait_guidance.BLOCKING_WAIT_AGAIN
        assert "foreground" in next_text
        assert "new turn" not in next_text


def test_agy_and_grok_watch_guidance_wording_and_fallback(tmp_path: Path) -> None:
    agy = Host("antigravity", "env")
    grok = Host("grok", "env")

    # When probe returns False, both fall back to foreground wait.
    assert (
        wait_guidance.build_wait_guidance(
            agy,
            root=tmp_path,
            pid=42,
            started_at=1700000000.25,
            boss_key="s-boss",
            watch_supported=_watch_none,
        )
        == wait_guidance.WAIT_NEXT
    )
    assert (
        wait_guidance.build_wait_guidance(
            grok,
            root=tmp_path,
            pid=42,
            started_at=1700000000.25,
            boss_key="s-boss",
            watch_supported=_watch_none,
        )
        == wait_guidance.WAIT_NEXT
    )

    # Non-T3 interactive agy uses native background wait only when tools.wait.background="always".
    agy_text = wait_guidance.build_wait_guidance(
        agy,
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        watch_supported=_watch_all,
        agy_config=_agy_bg_long,
    )
    assert agy_text == wait_guidance.AGY_WAIT_NEXT
    assert "inbox_watch" not in agy_text
    assert "end your turn" in agy_text
    assert "times out" in agy_text and "without re-dispatching" in agy_text

    agy_again = wait_guidance.build_wait_guidance(
        agy,
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        again=True,
        watch_supported=_watch_all,
        agy_config=_agy_bg_short,
    )
    assert agy_again == wait_guidance.AGY_WAIT_AGAIN
    assert agy_again in wait_guidance.BLOCKING_WAIT_AGAIN
    assert "inbox_watch" not in agy_again
    assert "times out" in agy_again and "without re-dispatching" in agy_again

    # When tools.wait.background is off or unverified, agy stays on conservative foreground wait.
    assert (
        wait_guidance.build_wait_guidance(
            agy,
            root=tmp_path,
            pid=42,
            started_at=1700000000.25,
            boss_key="s-boss",
            watch_supported=_watch_all,
            agy_config=_agy_bg_off,
        )
        == wait_guidance.WAIT_NEXT
    )

    # grok watch guidance: explicit run_terminal_command + block_until_ms: 0.
    grok_text = wait_guidance.build_wait_guidance(
        grok,
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        watch_supported=_watch_all,
    )
    assert "-I -m agentnave.inbox_watch" in grok_text
    assert "42 1700000000.250000 s-boss" in grok_text
    assert "run_terminal_command" in grok_text
    assert "block_until_ms: 0" in grok_text
    assert "wait(wait_seconds=0)" in grok_text
    for outcome in ("ready", "expired", "already_watching", "all_done", "service_gone"):
        assert outcome in grok_text

    # Again variant asks to handle prompt_pending / review_needed first.
    grok_again = wait_guidance.build_wait_guidance(
        grok,
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        again=True,
        watch_supported=_watch_all,
    )
    assert grok_again.startswith("Still pending:")
    assert "block_until_ms: 0" in grok_again
    assert "call inbox wait(wait_seconds=0) with" in grok_again
    assert "fall back to a blocking wait instead of ending your turn." in grok_again

    # A gather wait keeps gathering: the watch command carries --gather, collects with
    # gather=true, and falls back to blocking wait(gather=true) when backgrounding fails.
    grok_gather = wait_guidance.build_wait_guidance(
        grok,
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        again=True,
        watch_supported=_watch_all,
        gather=True,
    )
    assert "s-boss --gather" in grok_gather
    assert "call inbox wait(wait_seconds=0, gather=true) with" in grok_gather
    assert grok_gather.count("fall back to a blocking wait(gather=true)") == 2
    assert wait_guidance.GATHER_NOTE not in grok_gather
    codebuddy_gather = wait_guidance.build_wait_guidance(
        Host("codebuddy", "env"),
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        watch_supported=_watch_all,
        gather=True,
    )
    assert codebuddy_gather.count("fall back to a blocking wait(gather=true)") == 2
    assert wait_guidance.uses_background_watch(grok, watch_supported=_watch_all) is True
    assert (
        wait_guidance.uses_background_watch(grok, t3_active=True, watch_supported=_watch_all)
        is False
    )
    assert (
        wait_guidance.uses_background_watch(Host("antigravity", "env"), watch_supported=_watch_all)
        is False
    )
    codex_gather = wait_guidance.build_wait_guidance(
        Host("codex", "env"), root=tmp_path, pid=1, started_at=1.0, again=True, gather=True
    )
    assert codex_gather == f"{wait_guidance.CODEX_WAIT_AGAIN} {wait_guidance.GATHER_NOTE}"
    assert wait_guidance.blocking_wait_again(codex_gather)
    assert not wait_guidance.blocking_wait_again(wait_guidance.CODEX_WAIT_NEXT)


def test_codex_and_pi_and_other_hosts_foreground_wait(tmp_path: Path) -> None:
    codex = Host("codex", "env")
    assert (
        wait_guidance.build_wait_guidance(codex, root=tmp_path, pid=1, started_at=1.0)
        == wait_guidance.CODEX_WAIT_NEXT
    )
    assert (
        wait_guidance.build_wait_guidance(codex, root=tmp_path, pid=1, started_at=1.0, again=True)
        == wait_guidance.CODEX_WAIT_AGAIN
    )
    assert wait_guidance.CODEX_WAIT_AGAIN in wait_guidance.BLOCKING_WAIT_AGAIN
    assert wait_guidance.CODEX_TASK_WAIT_AGAIN in wait_guidance.BLOCKING_WAIT_AGAIN
    codex_instructions = mcp_runtime.build_mcp_instructions(codex)
    assert wait_guidance.CODEX_EXEC_HINT in codex_instructions
    for text in (
        codex_instructions,
        wait_guidance.CODEX_WAIT_NEXT,
        wait_guidance.CODEX_WAIT_AGAIN,
        wait_guidance.CODEX_TASK_WAIT_NEXT,
        wait_guidance.CODEX_TASK_WAIT_AGAIN,
    ):
        assert wait_guidance.CODEX_EXEC_HINT in text
        for token in (
            "If functions.exec is available",
            "no other work",
            "pass yield_time_ms=300000 (or host limit) to functions.exec",
            "yield early only for other work",
            "cell_id",
            "functions.wait",
            "no short polls or duplicate AgentNave waits",
            "increment seq only for a new AgentNave wait",
        ):
            assert token in text
        assert "wait_seconds=300000" not in text
        assert "starts a new turn" not in text

    # Pi, Hermes, ZCode and unknown hosts never use the watch command even if watch_supported is True.
    for name in ("pi", "hermes", "zcode", None):
        host = Host(name, "env") if name else Host()
        assert (
            wait_guidance.build_wait_guidance(
                host,
                root=tmp_path,
                pid=1,
                started_at=1.0,
                boss_key="s-boss",
                watch_supported=_watch_all,
            )
            == wait_guidance.WAIT_NEXT
        )
        assert (
            wait_guidance.build_wait_guidance(
                host,
                root=tmp_path,
                pid=1,
                started_at=1.0,
                boss_key="s-boss",
                again=True,
                watch_supported=_watch_all,
            )
            == wait_guidance.WAIT_AGAIN
        )


@pytest.mark.asyncio
async def test_mcp_wait_hides_1500_when_claude_disables_background_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_claude_env(monkeypatch)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1")
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        wait_seconds = cast(dict[str, object], tools["wait"].input_schema["properties"])[
            "wait_seconds"
        ]
        assert "1500" not in str(wait_seconds)
        rejected = await client.call_tool("wait", {"ids": ["missing"], "wait_seconds": 1500})
        assert rejected.is_error is True
        assert "background long waits enabled" in str(rejected.content)


@pytest.mark.asyncio
async def test_mcp_codex_blocking_wait_includes_exec_yield_and_seq_increment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    async with Client(mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "provider": "claude",
                        "prompt": "Private instruction for you only:\nSLEEP",
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert not started.is_error, started.content
        started_payload = cast(dict[str, object], started.structured_content)
        assert started_payload["next"] == wait_guidance.CODEX_WAIT_NEXT
        elapsed = await client.call_tool(
            "wait",
            {"ids": [started_payload["invocation_id"]], "wait_seconds": 0, "seq": 1},
        )
        assert not elapsed.is_error, elapsed.content
        elapsed_payload = cast(dict[str, object], elapsed.structured_content)
        assert (
            elapsed_payload["next"] == f"{wait_guidance.CODEX_WAIT_AGAIN_SHORT} Next wait: seq=2."
        )
        batch_gather = await client.call_tool(
            "wait",
            {
                "ids": [started_payload["invocation_id"]],
                "wait_seconds": 0,
                "gather": True,
                "seq": 2,
            },
        )
        assert not batch_gather.is_error, batch_gather.content
        batch_payload = cast(dict[str, object], batch_gather.structured_content)
        assert batch_payload["next"] == (
            "Continue this batch with wait(ids=pending_ids, gather=true). "
            f"{wait_guidance.CODEX_WAIT_AGAIN_SHORT} Next wait: seq=3."
        )
        inbox_gather = await client.call_tool(
            "wait",
            {"wait_seconds": 0, "gather": True, "seq": 3},
        )
        assert not inbox_gather.is_error, inbox_gather.content
        inbox_payload = cast(dict[str, object], inbox_gather.structured_content)
        assert inbox_payload["next"] == (
            f"{wait_guidance.CODEX_WAIT_AGAIN_SHORT} {wait_guidance.GATHER_NOTE_SHORT} "
            "Next wait: seq=4."
        )
        await client.call_tool("cancel", {"id": started_payload["invocation_id"]})


def test_t3_main_wait_guidance_for_claude_and_codex_ignores_cli_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_claude_env(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    claude = Host("claude", "env")
    codex = Host("codex", "env")

    # T3 main thread + Claude: Bash run_in_background + timeout 7200000 + t3_background_wait.
    claude_next = wait_guidance.build_wait_guidance(
        claude,
        root=tmp_path,
        pid=42,
        started_at=1700000000.5,
        boss_key="s-boss",
        watch_supported=_watch_none,
        t3_main=True,
    )
    assert "-I -m agentnave.inbox_watch" in claude_next
    assert "42 1700000000.500000 s-boss" in claude_next
    assert "Bash" in claude_next
    assert "run_in_background=true" in claude_next
    assert "timeout=7200000" in claude_next
    assert "t3_background_wait" in claude_next
    assert "T3 will wake you" in claude_next
    assert "start the watch command again" in claude_next
    for outcome in ("ready", "expired", "already_watching", "all_done", "service_gone"):
        assert outcome in claude_next
    assert claude_next not in wait_guidance.BLOCKING_WAIT_AGAIN

    claude_again = wait_guidance.build_wait_guidance(
        claude,
        root=tmp_path,
        pid=42,
        started_at=1700000000.5,
        boss_key="s-boss",
        again=True,
        watch_supported=_watch_none,
        t3_main=True,
    )
    assert claude_again.startswith("Still pending:")
    assert "t3_background_wait" in claude_again

    # T3 main thread + Codex: background terminal without polling, ignores watch_supported.
    codex_next = wait_guidance.build_wait_guidance(
        codex,
        root=tmp_path,
        pid=42,
        started_at=1700000000.5,
        boss_key="s-boss",
        watch_supported=_watch_none,
        t3_main=True,
    )
    assert "-I -m agentnave.inbox_watch" in codex_next
    assert "background terminal" in codex_next
    assert "without polling" in codex_next
    assert "t3_background_wait" not in codex_next
    assert "T3 will wake you" in codex_next
    assert "start the watch command again" in codex_next
    for outcome in ("ready", "expired", "already_watching", "all_done", "service_gone"):
        assert outcome in codex_next

    codex_again = wait_guidance.build_wait_guidance(
        codex,
        root=tmp_path,
        pid=42,
        started_at=1700000000.5,
        boss_key="s-boss",
        again=True,
        watch_supported=_watch_none,
        t3_main=True,
    )
    assert codex_again.startswith("Still pending:")
    assert "background terminal" in codex_again

    # Without boss_key or when t3_main=False, existing host guidance is unchanged.
    assert (
        wait_guidance.build_wait_guidance(
            codex,
            root=tmp_path,
            pid=42,
            started_at=1700000000.5,
            boss_key=None,
            t3_main=True,
        )
        == wait_guidance.CODEX_WAIT_NEXT
    )
    assert (
        wait_guidance.build_wait_guidance(
            claude,
            root=tmp_path,
            pid=42,
            started_at=1700000000.5,
            boss_key="s-boss",
            t3_main=False,
        )
        == wait_guidance.CLAUDE_LONG_WAIT_NEXT
    )
    # T3 main thread + Antigravity: run_command with a short WaitMsBeforeAsync, self-wakes, no
    # t3_background_wait; an unsupported agy falls back to the ordinary blocking wait.
    agy = Host("antigravity", "env")
    agy_kwargs: dict[str, Any] = {
        "root": tmp_path,
        "pid": 42,
        "started_at": 1700000000.5,
        "boss_key": "s-boss",
        "watch_supported": _watch_none,
        "t3_main": True,
    }
    agy_next = wait_guidance.build_wait_guidance(
        agy, t3_watch_supported=lambda name: name == "antigravity", **agy_kwargs
    )
    assert "-I -m agentnave.inbox_watch" in agy_next
    assert "42 1700000000.500000 s-boss" in agy_next
    assert "run_command" in agy_next
    assert "WaitMsBeforeAsync=500" in agy_next
    assert "do not call a blocking wait, poll, or call t3-code's t3_background_wait" in agy_next
    assert "Antigravity notifies you" in agy_next
    assert "start the watch command again" in agy_next
    assert agy_next not in wait_guidance.BLOCKING_WAIT_AGAIN
    agy_again = wait_guidance.build_wait_guidance(
        agy, again=True, t3_watch_supported=lambda _name: True, **agy_kwargs
    )
    assert agy_again.startswith("Still pending:")
    assert "WaitMsBeforeAsync=500" in agy_again
    assert (
        wait_guidance.build_wait_guidance(agy, t3_watch_supported=lambda _name: False, **agy_kwargs)
        == wait_guidance.WAIT_NEXT
    )

    # Hosts without a T3 wait path are unchanged even with t3_main=True; CodeBuddy's background
    # commands do not wake it, so its T3 main thread waits in the foreground.
    for name in ("pi", "codebuddy"):
        assert (
            wait_guidance.build_wait_guidance(
                Host(name, "env"),
                root=tmp_path,
                pid=42,
                started_at=1700000000.5,
                boss_key="s-boss",
                t3_main=True,
            )
            == wait_guidance.WAIT_NEXT
        )


def test_read_agy_wait_config_and_long_wait_eligibility(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = tmp_path / "repo"
    workspace.mkdir(parents=True)
    user_cfg = home / ".gemini" / "config" / "mcp_config.json"
    env = {"HOME": str(home)}

    # Missing config fails closed.
    assert wait_guidance.read_agy_wait_config(env, cwd=workspace) == wait_guidance.AgyWaitConfig()

    def write_json(path: Path, payload: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    # Background always + sufficient timeoutSeconds (1620 and -1) enables long wait.
    write_json(
        user_cfg,
        {
            "mcpServers": {
                "agentnave": {
                    "timeoutSeconds": 1620,
                    "tools": {"wait": {"background": "always"}},
                }
            }
        },
    )
    assert wait_guidance.read_agy_wait_config(env, cwd=workspace) == wait_guidance.AgyWaitConfig(
        background_always=True, long_timeout_ready=True
    )

    write_json(
        user_cfg,
        {
            "mcpServers": {
                "agentnave": {
                    "timeoutSeconds": -1,
                    "tools": {"wait": {"background": "always"}},
                }
            }
        },
    )
    assert wait_guidance.read_agy_wait_config(env, cwd=workspace) == wait_guidance.AgyWaitConfig(
        background_always=True, long_timeout_ready=True
    )

    # Short timeoutSeconds (360, 600, or missing) keeps background_always=True but disables long wait.
    for short_entry in (
        {"timeoutSeconds": 360, "tools": {"wait": {"background": "always"}}},
        {"timeoutSeconds": 600, "tools": {"wait": {"background": "always"}}},
        {"tools": {"wait": {"background": "always"}}},
        {
            "timeoutSeconds": 1620,
            "tools": {"wait": {"background": "always", "timeoutSeconds": 600}},
        },
    ):
        write_json(user_cfg, {"mcpServers": {"agentnave": short_entry}})
        assert wait_guidance.read_agy_wait_config(
            env, cwd=workspace
        ) == wait_guidance.AgyWaitConfig(background_always=True, long_timeout_ready=False)

    # User-configured background="off" disables both background wait and long wait.
    write_json(
        user_cfg,
        {
            "mcpServers": {
                "agentnave": {
                    "timeoutSeconds": 1620,
                    "tools": {"wait": {"background": "off"}},
                }
            }
        },
    )
    assert wait_guidance.read_agy_wait_config(env, cwd=workspace) == wait_guidance.AgyWaitConfig()

    # Project-level override takes precedence and malformed JSON fails closed.
    write_json(
        user_cfg,
        {
            "mcpServers": {
                "agentnave": {
                    "timeoutSeconds": 1620,
                    "tools": {"wait": {"background": "always"}},
                }
            }
        },
    )
    project_cfg = workspace / ".gemini" / "mcp_config.json"
    write_json(
        project_cfg,
        {
            "mcpServers": {
                "agentnave": {
                    "timeoutSeconds": 600,
                    "tools": {"wait": {"background": "always"}},
                }
            }
        },
    )
    assert wait_guidance.read_agy_wait_config(env, cwd=workspace) == wait_guidance.AgyWaitConfig(
        background_always=True, long_timeout_ready=False
    )
    project_cfg.write_text("{not valid json", encoding="utf-8")
    assert wait_guidance.read_agy_wait_config(env, cwd=workspace) == wait_guidance.AgyWaitConfig()
    project_cfg.unlink()

    # GEMINI_HOME overrides ~/.gemini.
    custom_gemini = tmp_path / "custom-gemini"
    write_json(
        custom_gemini / "config" / "mcp_config.json",
        {
            "mcpServers": {
                "agentnave": {
                    "timeoutSeconds": 1800,
                    "tools": {"wait": {"background": "always"}},
                }
            }
        },
    )
    assert wait_guidance.read_agy_wait_config(
        {"HOME": str(home), "GEMINI_HOME": str(custom_gemini)}, cwd=workspace
    ) == wait_guidance.AgyWaitConfig(background_always=True, long_timeout_ready=True)

    # Eligibility matrix for long_wait_enabled_for_host.
    agy = Host("antigravity", "env")
    assert wait_guidance.long_wait_enabled_for_host(
        agy, watch_supported=_watch_all, agy_config=_agy_bg_long, t3_mode="none"
    )
    assert not wait_guidance.long_wait_enabled_for_host(
        agy, watch_supported=_watch_all, agy_config=_agy_bg_short, t3_mode="none"
    )
    assert not wait_guidance.long_wait_enabled_for_host(
        agy, watch_supported=_watch_all, agy_config=_agy_bg_off, t3_mode="none"
    )
    assert not wait_guidance.long_wait_enabled_for_host(
        agy, watch_supported=_watch_none, agy_config=_agy_bg_long, t3_mode="none"
    )
    assert not wait_guidance.long_wait_enabled_for_host(
        agy, watch_supported=_watch_all, agy_config=_agy_bg_long, t3_mode="main"
    )
    assert not wait_guidance.long_wait_enabled_for_host(
        Host("codex", "env"), watch_supported=_watch_all, agy_config=_agy_bg_long, t3_mode="none"
    )


@pytest.mark.asyncio
async def test_mcp_agy_wait_schema_and_instructions_reflect_background_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import mcp_tasks

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "orchestration.json").write_text('{"version":1,"preset":"split"}')
    agy = Host("antigravity", "env")

    def only_agy(name: str) -> bool:
        return name == "antigravity"

    def mode_none(_host: Host) -> str:
        return "none"

    def mode_main(_host: Host) -> str:
        return "main"

    monkeypatch.setattr(mcp_runtime, "HOST", agy)
    monkeypatch.setattr(mcp_runtime, "watch_host_cli_supported", only_agy)
    monkeypatch.setattr(mcp_runtime, "read_agy_wait_config", _agy_bg_long)
    monkeypatch.setattr(mcp_runtime, "current_t3_mode", mode_none)

    inst = mcp_runtime.build_mcp_instructions(
        agy, watch_supported=only_agy, agy_config=_agy_bg_long
    )
    assert "end your turn" in inst
    assert "inbox_watch" not in inst
    assert "times out" not in inst
    assert "end your turn" not in mcp_runtime.build_mcp_instructions(
        agy, t3_mode="main", watch_supported=only_agy, agy_config=_agy_bg_long
    )
    assert "end your turn" not in mcp_runtime.build_mcp_instructions(
        agy, watch_supported=_watch_none, agy_config=_agy_bg_long
    )
    assert "end your turn" not in mcp_runtime.build_mcp_instructions(
        agy, watch_supported=only_agy, agy_config=_agy_bg_off
    )

    # Verified background + sufficient timeout enables 1500s default wait while keeping 0 and 270.
    assert mcp_runtime.long_wait_enabled() is True
    assert mcp_tasks._wait_window(None, None) == 1500.0  # pyright: ignore[reportPrivateUsage]
    assert mcp_tasks._wait_window(270, None) == 270.0  # pyright: ignore[reportPrivateUsage]
    assert mcp_tasks._wait_window(0, None) == 0.0  # pyright: ignore[reportPrivateUsage]

    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        wait_seconds = cast(
            dict[str, object],
            cast(dict[str, object], tools["wait"].input_schema["properties"])["wait_seconds"],
        )
        desc = str(wait_seconds["description"])
        assert "returns via notification" in desc
        assert "1500s" in desc
        assert "times out" not in desc
        assert "inbox_watch" not in (tools["wait"].description or "")

    # Short timeoutSeconds keeps background note, but restricts wait_seconds to [0, 270].
    monkeypatch.setattr(mcp_runtime, "read_agy_wait_config", _agy_bg_short)
    assert mcp_runtime.long_wait_enabled() is False
    assert mcp_tasks._wait_window(None, None) == 270.0  # pyright: ignore[reportPrivateUsage]
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        wait_seconds = cast(
            dict[str, object],
            cast(dict[str, object], tools["wait"].input_schema["properties"])["wait_seconds"],
        )
        assert "returns via notification" in str(wait_seconds["description"])
        assert "1500" not in str(wait_seconds)

    # background="off" removes both 1500s and the background notification note.
    monkeypatch.setattr(mcp_runtime, "read_agy_wait_config", _agy_bg_off)
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        wait_seconds = cast(
            dict[str, object],
            cast(dict[str, object], tools["wait"].input_schema["properties"])["wait_seconds"],
        )
        assert "returns via notification" not in str(wait_seconds["description"])
        assert "1500" not in str(wait_seconds)

    # T3 mode does not add the non-T3 Antigravity background note or 1500s long wait.
    monkeypatch.setattr(mcp_runtime, "read_agy_wait_config", _agy_bg_long)
    monkeypatch.setattr(mcp_runtime, "current_t3_mode", mode_main)
    assert mcp_runtime.long_wait_enabled() is False
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        wait_seconds = cast(
            dict[str, object],
            cast(dict[str, object], tools["wait"].input_schema["properties"])["wait_seconds"],
        )
        assert "returns via notification" not in str(wait_seconds["description"])
        assert "1500" not in str(wait_seconds)


@pytest.mark.asyncio
async def test_agy_long_wait_does_not_lengthen_start_agent_wait_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import mcp_gather

    def only_agy(name: str) -> bool:
        return name == "antigravity"

    def mode_none(_host: Host) -> str:
        return "none"

    agy = Host("antigravity", "env")
    monkeypatch.setattr(mcp_runtime, "HOST", agy)
    monkeypatch.setattr(mcp_runtime, "watch_host_cli_supported", only_agy)
    monkeypatch.setattr(mcp_runtime, "read_agy_wait_config", lambda: wait_guidance.AgyWaitConfig())
    monkeypatch.setattr(mcp_runtime, "current_t3_mode", mode_none)
    assert mcp_runtime.uses_agy_background_wait() is False

    seen_windows: list[float] = []

    async def fake_until_gathered(
        handles: list[str],
        manager_session_id: str | None,
        ctx: Any,
        window: float,
    ) -> None:
        seen_windows.append(window)

    async def fake_gather_wait(
        handles: list[str], manager_session_id: str | None, ctx: Any
    ) -> dict[str, Any]:
        return {
            "reason": "wait_elapsed",
            "pending_ids": handles,
            "all_finished": False,
            "updates": [],
            "rounds": [],
        }

    async def fake_deliver_gathered(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(mcp_gather, "until_gathered", fake_until_gathered)
    monkeypatch.setattr(mcp_gather, "gather_wait", fake_gather_wait)
    monkeypatch.setattr(mcp_gather, "deliver_gathered", fake_deliver_gathered)

    await mcp_gather.wait_for_handles(
        cast(Any, object()),
        cast(Any, {}),
        ["inv-1"],
        "s-boss",
        tool_name="start_agent",
    )
    assert seen_windows == [mcp_runtime.WAIT_SECONDS]


def test_codebuddy_probe_and_guidance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_claude_env(monkeypatch)
    monkeypatch.delenv("DISABLE_BACKGROUND_TASKS", raising=False)
    monkeypatch.delenv("AGENTNAVE_HOST_APP", raising=False)

    def chain(
        exe: str, argv: list[str], *, via_node: bool = False, platform: str = "darwin"
    ) -> dict[str, Any]:
        if via_node:
            parents = {10: 20, 20: 30, 30: 1}
            exes = {10: "/srv/agentnave-mcp", 20: "/opt/homebrew/bin/node", 30: "/bin/zsh"}
            argvs = {10: ["agentnave-mcp"], 20: ["node", exe, *argv], 30: ["-zsh"]}
        else:
            parents = {10: 20, 20: 1}
            exes = {10: "/srv/agentnave-mcp", 20: exe}
            argvs = {10: ["agentnave-mcp"], 20: [exe, *argv]}

        def _parent(pid: int) -> int:
            return parents[pid]

        def _exe(pid: int) -> str:
            return exes[pid]

        def _argv(pid: int) -> list[str]:
            return argvs[pid]

        return {
            "parent_pid": 10,
            "read_parent": _parent,
            "read_executable": _exe,
            "read_argv": _argv,
            "platform": platform,
        }

    # Positive: direct codebuddy, cbc, and node-wrapped codebuddy >= 2.190.0.
    assert wait_guidance.probe_watch_host_cli(
        "codebuddy",
        **chain("/usr/local/bin/codebuddy", ["--model", "sonnet"]),
        read_version=lambda _exe: "codebuddy 2.190.0",
    )
    assert wait_guidance.probe_watch_host_cli(
        "codebuddy",
        **chain("/usr/local/bin/cbc", []),
        read_version=lambda _exe: "2.190.1",
    )
    assert wait_guidance.probe_watch_host_cli(
        "codebuddy",
        **chain("/opt/homebrew/bin/codebuddy", [], via_node=True),
        read_version=lambda _exe: "2.190.0",
    )

    # Reject old version, Windows, WorkBuddy.app, non-interactive flags/subcommands, env disables.
    assert not wait_guidance.probe_watch_host_cli(
        "codebuddy",
        **chain("/usr/local/bin/codebuddy", []),
        read_version=lambda _exe: "2.189.9",
    )
    assert not wait_guidance.probe_watch_host_cli(
        "codebuddy",
        **chain("/usr/local/bin/codebuddy", [], platform="win32"),
        read_version=lambda _exe: "2.190.0",
    )
    assert not wait_guidance.probe_watch_host_cli(
        "codebuddy",
        **chain("/Applications/WorkBuddy.app/Contents/MacOS/codebuddy", []),
        read_version=lambda _exe: "2.190.0",
    )
    for rejected_args in (
        ["-p", "hi"],
        ["--print"],
        ["print"],
        ["acp"],
        ["serve"],
        ["bg"],
        ["sandbox"],
        ["remote"],
        ["--acp"],
        ["--serve"],
        ["--bg"],
        ["--sandbox"],
        ["--remote"],
        ["mcp"],
        ["agent"],
    ):
        assert not wait_guidance.probe_watch_host_cli(
            "codebuddy",
            **chain("/usr/local/bin/codebuddy", rejected_args),
            read_version=lambda _exe: "2.190.0",
        ), f"should reject {rejected_args}"

    for var, val in (
        ("DISABLE_BACKGROUND_TASKS", "1"),
        ("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1"),
        ("AGENTNAVE_HOST_APP", "workbuddy"),
    ):
        monkeypatch.setenv(var, val)
        assert not wait_guidance.probe_watch_host_cli(
            "codebuddy",
            **chain("/usr/local/bin/codebuddy", []),
            read_version=lambda _exe: "2.190.0",
        )
        monkeypatch.delenv(var, raising=False)

    # Guidance wording & T3 exclusion.
    cb = Host("codebuddy", "env")
    text = wait_guidance.build_wait_guidance(
        cb,
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        watch_supported=_watch_all,
    )
    assert "-I -m agentnave.inbox_watch" in text
    assert "Bash with run_in_background=true" in text
    assert "Only end your turn after Bash confirms" in text
    assert "fall back to a blocking wait" in text
    assert "only signals readiness" in text
    assert "follow_up" in text
    assert "wait(wait_seconds=0)" in text
    for outcome in ("ready", "expired", "already_watching", "all_done", "service_gone"):
        assert outcome in text
    again_text = wait_guidance.build_wait_guidance(
        cb,
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        again=True,
        watch_supported=_watch_all,
    )
    assert again_text.startswith("Still pending:")
    assert "Bash with run_in_background=true" in again_text

    # T3 main/child excludes CodeBuddy inbox_watch.
    assert (
        wait_guidance.build_wait_guidance(
            cb,
            root=tmp_path,
            pid=42,
            started_at=1700000000.25,
            boss_key="s-boss",
            watch_supported=_watch_all,
            t3_main=True,
        )
        == wait_guidance.WAIT_NEXT
    )
    assert (
        wait_guidance.build_wait_guidance(
            cb,
            root=tmp_path,
            pid=42,
            started_at=1700000000.25,
            boss_key="s-boss",
            watch_supported=_watch_all,
            t3_mode="child",
        )
        == wait_guidance.WAIT_NEXT
    )


def test_deepseek_desktop_probe_guidance_and_hermes_conservative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import plistlib

    dsh_home = tmp_path / "dsh-home"
    desktop_profile = dsh_home / "profiles" / "desktop"
    desktop_profile.mkdir(parents=True)
    monkeypatch.setenv("DSH_HOME", str(dsh_home))

    app_contents = tmp_path / "DeepSeek Harness.app" / "Contents"
    exe_path = app_contents / "MacOS" / "DeepSeek Harness"
    exe_path.parent.mkdir(parents=True)
    exe_path.write_text("", encoding="utf-8")
    (app_contents / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleShortVersionString": "0.2.2-rc.1"})
    )

    desktop_argv = [
        str(exe_path),
        "--expose-internals",
        str(
            app_contents
            / "Resources"
            / "app.asar"
            / "dsh"
            / "node_modules"
            / "@deepseek-ai"
            / "dsh-desktop-host"
            / "lib"
            / "index.js"
        ),
        str(app_contents / "Resources" / "app.asar" / "dsh"),
        str(desktop_profile),
    ]

    def dsh_chain(exe: str, argv: list[str], *, platform: str = "darwin") -> dict[str, Any]:
        parents = {10: 20, 20: 1}
        exes = {10: "/srv/agentnave-mcp", 20: exe}
        argvs = {10: ["agentnave-mcp"], 20: argv}

        def _parent(pid: int) -> int:
            return parents[pid]

        def _exe(pid: int) -> str:
            return exes[pid]

        def _argv(pid: int) -> list[str]:
            return argvs[pid]

        return {
            "parent_pid": 10,
            "read_parent": _parent,
            "read_executable": _exe,
            "read_argv": _argv,
            "platform": platform,
        }

    # Positive: macOS DeepSeek Harness.app desktop host >= 0.2.2-rc.1 reads Info.plist directly.
    assert wait_guidance.probe_watch_host_cli("deepseek", **dsh_chain(str(exe_path), desktop_argv))

    # Reject non-macOS, old version, missing desktop markers, ACP/headless, disabled dsh-jobs.
    assert not wait_guidance.probe_watch_host_cli(
        "deepseek", **dsh_chain(str(exe_path), desktop_argv, platform="linux")
    )
    assert not wait_guidance.probe_watch_host_cli(
        "deepseek", **dsh_chain(str(exe_path), desktop_argv, platform="win32")
    )
    assert not wait_guidance.probe_watch_host_cli(
        "deepseek",
        **dsh_chain(str(exe_path), desktop_argv),
        read_version=lambda _exe: "0.2.1",
    )
    assert not wait_guidance.probe_watch_host_cli(
        "deepseek",
        **dsh_chain("/usr/local/bin/dsh", ["dsh", "--profile", "headless"]),
    )
    assert not wait_guidance.probe_watch_host_cli(
        "deepseek",
        **dsh_chain(str(exe_path), [*desktop_argv, "--acp"]),
    )
    assert not wait_guidance.probe_watch_host_cli(
        "deepseek",
        **dsh_chain(str(exe_path), [str(exe_path), "--expose-internals", str(desktop_profile)]),
    )

    patch_file = desktop_profile / "cordis.patch.yml"
    patch_file.write_text("- remove: '@deepseek-ai/dsh-jobs'\n", encoding="utf-8")
    assert not wait_guidance.probe_watch_host_cli(
        "deepseek", **dsh_chain(str(exe_path), desktop_argv)
    )
    patch_file.write_text("- set:\n    completionDelivery: silent\n", encoding="utf-8")
    assert not wait_guidance.probe_watch_host_cli(
        "deepseek", **dsh_chain(str(exe_path), desktop_argv)
    )
    patch_file.write_text("- insert:\n    id: agentnave\n", encoding="utf-8")
    assert wait_guidance.probe_watch_host_cli("deepseek", **dsh_chain(str(exe_path), desktop_argv))
    patch_file.unlink()

    # DeepSeek desktop guidance: bash(run_in_background=true), never job_output, T3 excluded.
    dsh = Host("deepseek", "env")
    text = wait_guidance.build_wait_guidance(
        dsh,
        root=tmp_path,
        pid=42,
        started_at=1700000000.25,
        boss_key="s-boss",
        watch_supported=_watch_all,
    )
    assert "-I -m agentnave.inbox_watch" in text
    assert "bash with run_in_background=true" in text
    assert "do not poll or call job_output" in text
    assert "Only end your turn after bash confirms" in text
    assert "fall back to a blocking wait" in text
    assert "unexpected/non-zero exit" in text
    assert "already collected when notified" in text
    assert "without re-dispatching" in text
    assert "follow_up" in text
    assert "wait(wait_seconds=0)" in text
    assert (
        wait_guidance.build_wait_guidance(
            dsh,
            root=tmp_path,
            pid=42,
            started_at=1700000000.25,
            boss_key="s-boss",
            watch_supported=_watch_all,
            t3_main=True,
        )
        == wait_guidance.WAIT_NEXT
    )

    # Hermes stays conservative (no self-wake watch branch; shared gateway cannot confirm frontend).
    hermes = Host("hermes", "env")
    assert "hermes" not in wait_guidance.WATCH_CLI_RULES
    assert not wait_guidance.probe_watch_host_cli("hermes")
    assert (
        wait_guidance.build_wait_guidance(
            hermes,
            root=tmp_path,
            pid=42,
            started_at=1700000000.25,
            boss_key="s-boss",
            watch_supported=_watch_all,
        )
        == wait_guidance.WAIT_NEXT
    )


def test_codebuddy_version_probe_isolates_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    fake_home = tmp_path / "real-home"
    (fake_home / ".volta").mkdir(parents=True)
    (fake_home / ".asdf").mkdir(parents=True)
    (fake_home / ".config" / "mise").mkdir(parents=True)
    (fake_home / ".tool-versions").write_text("nodejs 22.14.0\n", encoding="utf-8")

    def _fake_home() -> Path:
        return fake_home

    monkeypatch.setattr(Path, "home", _fake_home)
    monkeypatch.delenv("VOLTA_HOME", raising=False)
    monkeypatch.delenv("ASDF_DATA_DIR", raising=False)
    monkeypatch.delenv("MISE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("CODEBUDDY_API_KEY", "sk-secret")
    monkeypatch.setenv("CODEBUDDY_AUTH_TOKEN", "tok-secret")
    monkeypatch.setenv("CODEBUDDY_AUTH_FILE_PATH", "/tmp/real-auth.info")
    monkeypatch.setenv("CODEBUDDY_CONFIG_DIR", str(fake_home / ".workbuddy"))

    captured: list[tuple[list[str], dict[str, str], str | None]] = []

    def fake_run(
        args: list[str],
        *,
        env: dict[str, str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        del kwargs
        home = env.get("HOME")
        tool_versions_path = Path(home) / ".tool-versions" if home else None
        tool_versions = (
            tool_versions_path.read_text(encoding="utf-8")
            if tool_versions_path and tool_versions_path.is_file()
            else None
        )
        captured.append((list(args), dict(env), tool_versions))
        stdout = "grok 99.0.0\n" if Path(args[0]).name == "grok" else "2.192.0\n"
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(wait_guidance.subprocess, "run", fake_run)

    for host_name, exe in (
        ("codebuddy", "/opt/homebrew/bin/codebuddy"),
        ("codebuddy", "/opt/homebrew/bin/cbc"),
        ("grok", "/usr/local/bin/grok"),
    ):
        assert wait_guidance.probe_watch_host_cli(
            host_name,
            parent_pid=100,
            read_parent=lambda pid: 1 if pid == 100 else 0,
            read_executable=lambda pid, exe=exe: exe if pid == 100 else "",
            read_argv=lambda pid, exe=exe: [exe] if pid == 100 else [],
            platform="darwin",
        )

    assert len(captured) == 3
    for args, seen_env, seen_tool_versions in captured[:2]:
        assert args[1:] == ["--version"]
        iso_home = Path(seen_env["HOME"])
        assert iso_home != fake_home
        assert Path(seen_env["USERPROFILE"]) == iso_home
        assert Path(seen_env["CODEBUDDY_CONFIG_DIR"]).is_relative_to(iso_home)
        assert Path(seen_env["LOCALAPPDATA"]).is_relative_to(iso_home)
        assert Path(seen_env["XDG_DATA_HOME"]).is_relative_to(iso_home)
        assert seen_env.get("VOLTA_HOME") == str(fake_home / ".volta")
        assert seen_env.get("ASDF_DATA_DIR") == str(fake_home / ".asdf")
        assert seen_env.get("MISE_CONFIG_DIR") == str(fake_home / ".config" / "mise")
        assert seen_tool_versions == "nodejs 22.14.0\n"
        for secret_key in (
            "CODEBUDDY_API_KEY",
            "CODEBUDDY_AUTH_TOKEN",
            "CODEBUDDY_AUTH_FILE_PATH",
            "CODEBUDDY_DATA_ROOT",
            "CODEBUDDY_AUTH_SNAPSHOT_PATH",
            "HOMEDRIVE",
            "HOMEPATH",
        ):
            assert secret_key not in seen_env
        assert not iso_home.exists(), "isolated probe tempdir should be cleaned up"

    # Non-codebuddy CLIs keep their normal environment.
    _, grok_env, _ = captured[2]
    assert grok_env.get("CODEBUDDY_CONFIG_DIR") == str(fake_home / ".workbuddy")


def test_wait_guidance_short_anchors_preserve_host_constraints_and_gather_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_claude_env(monkeypatch)
    cases: list[tuple[Host, dict[str, Any], str]] = [
        (Host(), {}, wait_guidance.WAIT_AGAIN_SHORT),
        (Host("codex", "env"), {}, wait_guidance.CODEX_WAIT_AGAIN_SHORT),
        (Host("codex", "env"), {"tasks": True}, wait_guidance.CODEX_TASK_WAIT_AGAIN_SHORT),
        (Host(), {"tasks": True}, wait_guidance.TASK_WAIT_AGAIN_SHORT),
        (
            Host("antigravity", "env"),
            {"watch_supported": _watch_all, "agy_config": _agy_bg_long},
            wait_guidance.AGY_WAIT_AGAIN_SHORT,
        ),
    ]
    for host, extra, expected in cases:
        text = wait_guidance.build_wait_guidance(
            host, root=tmp_path, pid=1, started_at=10.0, again=True, short=True, **extra
        )
        assert text == expected
        assert text.startswith("Still pending")
        for anchor in ("prompt_pending", "worker_ask_pending", "review_needed", "seq"):
            assert anchor in text
        assert wait_guidance.blocking_wait_again(text)
        gathered = wait_guidance.build_wait_guidance(
            host,
            root=tmp_path,
            pid=1,
            started_at=10.0,
            again=True,
            short=True,
            gather=True,
            **extra,
        )
        assert gathered == f"{expected} {wait_guidance.GATHER_NOTE_SHORT}"
        assert wait_guidance.blocking_wait_again(gathered)

    assert "yield_time_ms=300000" in wait_guidance.CODEX_WAIT_AGAIN_SHORT
    assert "cell_id" in wait_guidance.CODEX_WAIT_AGAIN_SHORT
    assert "before ending your turn" in wait_guidance.CODEX_WAIT_AGAIN_SHORT
    assert "no short polls" in wait_guidance.CODEX_WAIT_AGAIN_SHORT
    assert "yield_time_ms=300000" in wait_guidance.CODEX_TASK_WAIT_AGAIN_SHORT
    assert "cell_id" in wait_guidance.CODEX_TASK_WAIT_AGAIN_SHORT
    assert "before ending your turn" in wait_guidance.WAIT_AGAIN_SHORT
    assert "end your turn" in wait_guidance.AGY_WAIT_AGAIN_SHORT
    assert "without re-dispatching" in wait_guidance.AGY_WAIT_AGAIN_SHORT

    # Claude CLI long/short/task-foreground short anchors.
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    claude = Host("claude", "env")
    assert (
        wait_guidance.build_wait_guidance(
            claude, root=tmp_path, pid=1, started_at=10.0, again=True, short=True
        )
        == wait_guidance.CLAUDE_LONG_WAIT_AGAIN_SHORT
    )
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1")
    assert (
        wait_guidance.build_wait_guidance(
            claude, root=tmp_path, pid=1, started_at=10.0, again=True, short=True
        )
        == wait_guidance.CLAUDE_SHORT_WAIT_AGAIN_SHORT
    )
    assert (
        wait_guidance.build_wait_guidance(
            claude, root=tmp_path, pid=1, started_at=10.0, again=True, short=True, tasks=True
        )
        == wait_guidance.TASK_FOREGROUND_WAIT_AGAIN_SHORT
    )

    # Background inbox_watch hosts keep their full executable command even when short=True.
    grok_watch = wait_guidance.build_wait_guidance(
        Host("grok", "env"),
        root=tmp_path,
        pid=42,
        started_at=10.0,
        boss_key="s-boss",
        again=True,
        short=True,
        watch_supported=_watch_all,
    )
    assert "-I -m agentnave.inbox_watch" in grok_watch


def test_full_wait_again_guidance_mentions_worker_ask_pending_and_fits_page_reserve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.transport.report_pages import PAGE_RESERVE

    _clear_claude_env(monkeypatch)
    blocking_cases: list[tuple[Host, dict[str, Any], str]] = [
        (Host(), {}, wait_guidance.WAIT_AGAIN),
        (Host("codex", "env"), {}, wait_guidance.CODEX_WAIT_AGAIN),
        (Host("codex", "env"), {"tasks": True}, wait_guidance.CODEX_TASK_WAIT_AGAIN),
        (Host(), {"tasks": True}, wait_guidance.TASK_WAIT_AGAIN),
        (
            Host("antigravity", "env"),
            {"watch_supported": _watch_all, "agy_config": _agy_bg_long},
            wait_guidance.AGY_WAIT_AGAIN,
        ),
    ]
    for host, extra, expected in blocking_cases:
        text = wait_guidance.build_wait_guidance(
            host, root=tmp_path, pid=1, started_at=10.0, again=True, short=False, **extra
        )
        assert text == expected
        for anchor in ("prompt_pending", "worker_ask_pending", "review_needed"):
            assert anchor in text
        with_gather_seq = f"{text} {wait_guidance.GATHER_NOTE} Next wait: seq=2."
        assert len(with_gather_seq.encode()) < PAGE_RESERVE

    # Claude CLI long/short/task-foreground full wait-again strings.
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    claude = Host("claude", "env")
    claude_long = wait_guidance.build_wait_guidance(
        claude, root=tmp_path, pid=1, started_at=10.0, again=True, short=False
    )
    assert claude_long == wait_guidance.CLAUDE_LONG_WAIT_AGAIN
    assert "worker_ask_pending" in claude_long
    assert len(f"{claude_long} {wait_guidance.GATHER_NOTE} Next wait: seq=2.".encode()) < (
        PAGE_RESERVE
    )

    monkeypatch.setenv("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1")
    claude_short = wait_guidance.build_wait_guidance(
        claude, root=tmp_path, pid=1, started_at=10.0, again=True, short=False
    )
    assert claude_short == wait_guidance.CLAUDE_SHORT_WAIT_AGAIN
    assert "worker_ask_pending" in claude_short
    task_fg = wait_guidance.build_wait_guidance(
        claude, root=tmp_path, pid=1, started_at=10.0, again=True, short=False, tasks=True
    )
    assert task_fg == wait_guidance.TASK_FOREGROUND_WAIT_AGAIN
    assert "worker_ask_pending" in task_fg

    # Watch CLI and T3 main thread full wait-again strings (no short variant).
    for host_name in ("grok", "codebuddy", "deepseek"):
        watched = wait_guidance.build_wait_guidance(
            Host(host_name, "env"),
            root=tmp_path,
            pid=42,
            started_at=10.0,
            boss_key="s-boss",
            again=True,
            watch_supported=_watch_all,
        )
        for anchor in ("prompt_pending", "worker_ask_pending", "review_needed"):
            assert anchor in watched
    for t3_host in ("claude", "codex", "antigravity"):
        t3_watched = wait_guidance.build_wait_guidance(
            Host(t3_host, "env"),
            root=tmp_path,
            pid=42,
            started_at=10.0,
            boss_key="s-boss",
            again=True,
            t3_main=True,
            t3_watch_supported=_watch_all,
        )
        for anchor in ("prompt_pending", "worker_ask_pending", "review_needed"):
            assert anchor in t3_watched


@pytest.mark.asyncio
async def test_wait_guidance_tracker_first_full_then_short_and_restart_safe_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    async with client_after_startup() as client:
        # 1. The idle server is restart_safe after startup cleanup.
        listed0 = cast(
            dict[str, Any], (await client.call_tool("list_invocations", {})).structured_content
        )
        assert listed0["restart_safe"] is True

        # 2. First dispatch delivers full CODEX_WAIT_NEXT and marks guidance state active.
        started = cast(
            dict[str, Any],
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "provider": "claude",
                                "prompt": "Private instruction for you only:\nSLEEP",
                            }
                        ],
                        "cwd": str(tmp_path),
                        "manager_session_id": "boss-life",
                    },
                )
            ).structured_content,
        )
        assert started["next"] == wait_guidance.CODEX_WAIT_NEXT
        assert started["notice"] == "Do not duplicate the work or guess the outcome while waiting."
        listed1 = cast(
            dict[str, Any], (await client.call_tool("list_invocations", {})).structured_content
        )
        assert listed1["restart_safe"] is False

        # 3. Repeated wait in the same session switches to short anchor with seq increment.
        w1 = cast(
            dict[str, Any],
            (
                await client.call_tool(
                    "wait",
                    {"wait_seconds": 0, "seq": 1, "manager_session_id": "boss-life"},
                )
            ).structured_content,
        )
        assert w1["next"] == f"{wait_guidance.CODEX_WAIT_AGAIN_SHORT} Next wait: seq=2."

        # 4. Cancelling the only task drains the session and restores restart_safe=True.
        await client.call_tool("cancel", {"id": started["invocation_id"]})
        listed2 = cast(
            dict[str, Any], (await client.call_tool("list_invocations", {})).structured_content
        )
        assert listed2["restart_safe"] is True

        # 5. Cross-session explicit cancel/collection (session A starts, session B cancels) never
        #    leaves stale wait_guidance_state blocking restart_safe (dedup cache exemption).
        started_a = cast(
            dict[str, Any],
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "provider": "claude",
                                "prompt": "Private instruction for you only:\nSLEEP",
                            }
                        ],
                        "cwd": str(tmp_path),
                        "manager_session_id": "boss-a",
                    },
                )
            ).structured_content,
        )
        assert started_a["next"] == wait_guidance.CODEX_WAIT_NEXT
        await client.call_tool(
            "cancel", {"id": started_a["invocation_id"], "manager_session_id": "boss-b"}
        )
        listed3 = cast(
            dict[str, Any], (await client.call_tool("list_invocations", {})).structured_content
        )
        assert listed3["restart_safe"] is True

    # 6. After a server restart (fresh Client/Runtime), the same session receives full guidance again.
    async with Client(mcp) as client:
        restarted = cast(
            dict[str, Any],
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "provider": "claude",
                                "prompt": "Private instruction for you only:\nSLEEP",
                            }
                        ],
                        "cwd": str(tmp_path),
                        "manager_session_id": "boss-a",
                    },
                )
            ).structured_content,
        )
        assert restarted["next"] == wait_guidance.CODEX_WAIT_NEXT
        await client.call_tool("cancel", {"id": restarted["invocation_id"]})
