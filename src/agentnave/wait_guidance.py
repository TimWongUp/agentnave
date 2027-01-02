"""Host-specific receipt `next` guidance and wait capability checks (ADR-0114)."""

from __future__ import annotations

import json
import math
import os
import plistlib
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast
from xml.parsers.expat import ExpatError

from agentnave.inbox_snapshot import prepare_watch_lock
from agentnave.models import Host
from agentnave.process_info import (
    read_process_argv,
    read_process_executable,
    read_process_parent,
    read_process_started,
)
from agentnave.worker_env import without_worker_channel

WAIT_SECONDS = 270
LONG_WAIT_SECONDS = 1500
AGY_LONG_WAIT_MIN_TIMEOUT_SECONDS = 1620
ANTIGRAVITY_DESKTOP_MIN_VERSION = (2, 40, 1)
LONG_WAIT_SENTENCE = (
    "In sessions where background long waits are enabled, omitting waits up to 1500s "
    "(25 minutes) instead; pass 270 for the short window. "
)

WAIT_NEXT = (
    "Ends are not pushed: before ending your turn, call wait (omit ids, same "
    "manager_session_id) until all_finished."
)
WAIT_AGAIN = (
    "Still pending: reply to any new user message first, and handle any prompt_pending, "
    "worker_ask_pending, or review_needed, then call wait again "
    "before ending your turn; increment seq on each wait to distinguish repeated calls."
)

CODEX_EXEC_HINT = (
    "If functions.exec is available and you have no other work, pass yield_time_ms=300000 "
    "(or host limit) to functions.exec; yield early only for other work. For a running cell_id, "
    "wait on that cell with functions.wait using the same timeout (no short polls or duplicate "
    "AgentNave waits); increment seq only for a new AgentNave wait."
)
CODEX_WAIT_NEXT = (
    "Ends are not pushed: before ending your turn, call wait (omit ids, same "
    f"manager_session_id) until all_finished. {CODEX_EXEC_HINT}"
)
CODEX_WAIT_AGAIN = (
    "Still pending: reply to any new user message first, and handle any prompt_pending, "
    "worker_ask_pending, or review_needed, then call wait again before ending your turn. "
    f"{CODEX_EXEC_HINT}"
)

CLAUDE_LONG_WAIT_NEXT = (
    "Before ending your turn, call wait (omit ids and wait_seconds, same manager_session_id): "
    "Claude Code moves this long wait to the background and starts a new turn when results arrive."
)
CLAUDE_LONG_WAIT_AGAIN = (
    "Still pending: reply to any new user message first, and handle any prompt_pending, "
    "worker_ask_pending, or review_needed, then call wait again (omit ids and wait_seconds, "
    "same manager_session_id) before ending your turn — Claude Code moves it to the background "
    "and starts a new turn when results arrive; increment seq on each wait to distinguish "
    "repeated calls."
)

CLAUDE_SHORT_WAIT_NEXT = (
    "Background tasks are disabled in this Claude Code session: before ending your turn, call "
    f"wait(wait_seconds={WAIT_SECONDS}) (omit ids, same manager_session_id) until all_finished."
)
CLAUDE_SHORT_WAIT_AGAIN = (
    "Still pending (background tasks disabled): reply to any new user message first, and handle "
    "any prompt_pending, worker_ask_pending, or review_needed, then call "
    f"wait(wait_seconds={WAIT_SECONDS}) again before ending your turn; increment seq on each wait "
    "to distinguish repeated calls."
)

# Hosts that accept MCP Tasks: protocol capability only — whether the host UI backgrounds the
# task or starts a new turn depends on the host and its environment (ADR-0131).
TASK_WAIT_NEXT = (
    "Before ending your turn, call wait (omit ids and wait_seconds, same manager_session_id): "
    "it runs as an MCP wait task; if your host backgrounds it, wait for the host to deliver "
    "results, otherwise wait for it to return."
)
_TASK_WAIT_AGAIN_BASE = (
    "Still pending: reply to any new user message first, and handle any prompt_pending, "
    "worker_ask_pending, or review_needed, then call wait again (omit ids and wait_seconds, "
    "same manager_session_id) before ending your turn — it runs as an MCP wait task (if your "
    "host backgrounds it, wait for delivery; otherwise wait for it to return)"
)
TASK_WAIT_AGAIN = (
    f"{_TASK_WAIT_AGAIN_BASE}; increment seq on each wait to distinguish repeated calls."
)
CODEX_TASK_WAIT_NEXT = f"{TASK_WAIT_NEXT} {CODEX_EXEC_HINT}"
CODEX_TASK_WAIT_AGAIN = f"{_TASK_WAIT_AGAIN_BASE}. {CODEX_EXEC_HINT}"
TASK_FOREGROUND_WAIT_NEXT = (
    "Backgrounding of MCP tasks is disabled in this environment: before ending your turn, call "
    "wait (omit ids and wait_seconds, same manager_session_id); it runs as an MCP wait task and "
    "may stay in the foreground until results arrive."
)
TASK_FOREGROUND_WAIT_AGAIN = (
    "Still pending (task backgrounding disabled): reply to any new user message first, and handle "
    "any prompt_pending, worker_ask_pending, or review_needed, then call wait again (omit ids "
    "and wait_seconds, same manager_session_id) before ending your turn — it runs as an MCP wait "
    "task and may stay in the foreground until results arrive; increment seq on each wait to "
    "distinguish repeated calls."
)
TASK_ALREADY_WAITING = (
    "A wait task for this chat is already running and will deliver its results when ready: do not "
    "start another blocking wait (end your turn if your host runs it in the background). To check "
    "progress or collect ready results now, call wait(wait_seconds=0)."
)

# Non-T3 interactive agy CLI runs wait in the background via tools.wait.background="always"
# (ADR-0114).
AGY_WAIT_NEXT = (
    "Call wait (omit ids and wait_seconds, same manager_session_id), then end your turn: "
    "Antigravity runs it in the background and wakes you with the result. "
    "If a background wait times out, call wait again without re-dispatching."
)
AGY_WAIT_AGAIN = (
    "Still pending: reply to any new user message first, and handle any prompt_pending, "
    "worker_ask_pending, or review_needed, then call wait again (omit ids and wait_seconds, "
    "same manager_session_id) and end your turn — Antigravity wakes you with the result; "
    "increment seq on each wait. If a background wait times out, call wait again without "
    "re-dispatching."
)

WAIT_AGAIN_SHORT = (
    "Still pending: handle user messages, prompt_pending, worker_ask_pending, or "
    "review_needed first, then call wait again before ending your turn (increment seq)."
)
CODEX_WAIT_AGAIN_SHORT = (
    "Still pending: handle user messages, prompt_pending, worker_ask_pending, or "
    "review_needed first, then call wait again before ending your turn (increment seq only for a "
    "new wait; keep yield_time_ms=300000 on functions.exec and functions.wait for a running "
    "cell_id, no short polls or duplicate waits)."
)
CLAUDE_LONG_WAIT_AGAIN_SHORT = (
    "Still pending (background long wait): handle user messages, prompt_pending, "
    "worker_ask_pending, or review_needed first, then call wait again before ending your turn "
    "(omit ids/wait_seconds, increment seq)."
)
CLAUDE_SHORT_WAIT_AGAIN_SHORT = (
    "Still pending (no background tasks): handle user messages, prompt_pending, "
    "worker_ask_pending, or review_needed first, then call "
    f"wait(wait_seconds={WAIT_SECONDS}) again before ending your turn (increment seq)."
)
TASK_WAIT_AGAIN_SHORT = (
    "Still pending (MCP wait task): handle user messages, prompt_pending, "
    "worker_ask_pending, or review_needed first, then call wait again before ending your turn "
    "(omit ids/wait_seconds, increment seq)."
)
CODEX_TASK_WAIT_AGAIN_SHORT = (
    "Still pending (MCP wait task): handle user messages, prompt_pending, "
    "worker_ask_pending, or review_needed first, then call wait again before ending your turn "
    "(omit ids/wait_seconds; increment seq only for a new wait; keep yield_time_ms=300000 on "
    "functions.exec and functions.wait for a running cell_id, no short polls)."
)
TASK_FOREGROUND_WAIT_AGAIN_SHORT = (
    "Still pending (MCP task, foreground): handle user messages, prompt_pending, "
    "worker_ask_pending, or review_needed first, then call wait again before ending your turn "
    "(omit ids/wait_seconds, increment seq)."
)
AGY_WAIT_AGAIN_SHORT = (
    "Still pending (background wait): handle user messages, prompt_pending, "
    "worker_ask_pending, or review_needed first, then call wait again (omit ids/wait_seconds, "
    "increment seq) and end your turn without re-dispatching."
)

BLOCKING_WAIT_AGAIN = frozenset(
    {
        WAIT_AGAIN,
        CODEX_WAIT_AGAIN,
        CLAUDE_LONG_WAIT_AGAIN,
        CLAUDE_SHORT_WAIT_AGAIN,
        TASK_WAIT_AGAIN,
        CODEX_TASK_WAIT_AGAIN,
        TASK_FOREGROUND_WAIT_AGAIN,
        AGY_WAIT_AGAIN,
        WAIT_AGAIN_SHORT,
        CODEX_WAIT_AGAIN_SHORT,
        CLAUDE_LONG_WAIT_AGAIN_SHORT,
        CLAUDE_SHORT_WAIT_AGAIN_SHORT,
        TASK_WAIT_AGAIN_SHORT,
        CODEX_TASK_WAIT_AGAIN_SHORT,
        TASK_FOREGROUND_WAIT_AGAIN_SHORT,
        AGY_WAIT_AGAIN_SHORT,
    }
)

# Appended to blocking-wait guidance after a gather wait, so the next wait keeps gathering.
GATHER_NOTE = (
    "Pass gather=true on that wait too, so it returns only when all pending work has ended, "
    "or something needs your decision or went wrong."
)
GATHER_NOTE_SHORT = "Keep gather=true on wait."


def blocking_wait_again(text: str) -> bool:
    """Whether `text` asks for another blocking wait, with or without the gather note."""
    stripped = text.removesuffix(f" {GATHER_NOTE}").removesuffix(f" {GATHER_NOTE_SHORT}")
    return stripped in BLOCKING_WAIT_AGAIN


type WatchHostName = Literal["antigravity", "grok", "codebuddy", "deepseek", "claude"]

VERSION_PROBE_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class WatchCliRule:
    """Declarative eligibility rule for a host CLI that self-wakes on background commands."""

    host_name: WatchHostName
    basename_pattern: re.Pattern[str]
    min_version: tuple[int, ...]
    non_interactive_flags: frozenset[str]
    non_interactive_subcommands: frozenset[str] = frozenset()
    reject_path_parts: frozenset[str] = frozenset()
    reject_argv_pairs: tuple[tuple[str, str], ...] = ()
    allow_js_wrapper: bool = False


WATCH_CLI_RULES: dict[str, WatchCliRule] = {
    "antigravity": WatchCliRule(
        host_name="antigravity",
        basename_pattern=re.compile(r"^agy(?:-\d+(?:\.\d+)*)?\Z", re.IGNORECASE),
        min_version=(1, 5, 14),
        non_interactive_flags=frozenset(
            {"-p", "--print", "--prompt", "--input-format", "--output-format"}
        ),
        non_interactive_subcommands=frozenset({"acp"}),
        reject_path_parts=frozenset({"antigravity.app"}),
        reject_argv_pairs=(("--subclient_type", "hub"),),
    ),
    "grok": WatchCliRule(
        host_name="grok",
        basename_pattern=re.compile(r"^grok(?:-\d+(?:\.\d+)*)?\Z", re.IGNORECASE),
        min_version=(1, 0, 92),
        non_interactive_flags=frozenset({"-p", "--print", "--prompt", "--prompt-file"}),
        # T3 Code starts Grok as `grok agent ... stdio`: a non-interactive mode that cannot self-wake.
        non_interactive_subcommands=frozenset({"agent"}),
    ),
    "codebuddy": WatchCliRule(
        host_name="codebuddy",
        basename_pattern=re.compile(r"^(?:codebuddy|cbc)(?:-\d+(?:\.\d+)*)?\Z", re.IGNORECASE),
        min_version=(2, 190, 0),
        non_interactive_flags=frozenset(
            {
                "-p",
                "--print",
                "--prompt",
                "--input-format",
                "--output-format",
                "--acp",
                "--serve",
                "--bg",
                "--background",
                "--sandbox",
                "--remote",
                "--sdk-url",
                "--headless",
                "--non-interactive",
            }
        ),
        non_interactive_subcommands=frozenset(
            {
                "print",
                "acp",
                "serve",
                "bg",
                "sandbox",
                "remote",
                "mcp",
                "agent",
                "exec",
                "run",
                "daemon",
                "gateway",
                "bridge",
                "relay",
                "login",
                "logout",
                "config",
                "update",
                "doctor",
                "install",
                "uninstall",
                "plugin",
                "plugins",
            }
        ),
        reject_path_parts=frozenset({"workbuddy.app"}),
        allow_js_wrapper=True,
    ),
    "deepseek": WatchCliRule(
        host_name="deepseek",
        basename_pattern=re.compile(r"^deepseek harness\Z", re.IGNORECASE),
        min_version=(0, 2, 2),
        non_interactive_flags=frozenset(
            {
                "-p",
                "--print",
                "--prompt",
                "--headless",
                "--non-interactive",
                "--acp",
                "--serve",
                "--input-format",
                "--output-format",
            }
        ),
        non_interactive_subcommands=frozenset(
            {"acp", "headless", "serve", "daemon", "relay", "bridge"}
        ),
    ),
    # The Claude desktop app's own sessions only (_started_by_claude_desktop), and only for
    # requests that do not declare MCP Tasks (ADR-0131).
    "claude": WatchCliRule(
        host_name="claude",
        basename_pattern=re.compile(r"^claude\Z"),
        min_version=(2, 1, 299),
        non_interactive_flags=frozenset({"-p", "--print"}),
    ),
}

_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
_VERSION_RE = re.compile(r"\b(\d+(?:\.\d+)+)\b")
_WRAPPER_NAMES = frozenset(
    {
        "agentnave-mcp",
        "node",
        "bun",
        "deno",
        "uv",
        "uvx",
        "npx",
        "env",
        "sh",
        "bash",
        "zsh",
        "fish",
        "dash",
    }
)
_SERVICE_LAUNCHERS = frozenset({"agentnave-mcp", "uv", "uvx"})
_PYTHON_NAME = re.compile(r"python(?:3(?:\.\d+)?)?\Z")
_WATCH_HOST_CACHE: dict[str, bool] = {}


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY_ENV


def _claude_auto_background_ms() -> float | None:
    raw = os.environ.get("CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "").strip()
    if not raw:
        return None
    try:
        ms = float(raw)
    except ValueError:
        return None
    return ms if math.isfinite(ms) else None


def claude_background_disabled() -> bool:
    """True when Claude Code's environment disables automatic backgrounding of long MCP waits."""
    if _env_truthy("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS") or _env_truthy(
        "CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND"
    ):
        return True
    ms = _claude_auto_background_ms()
    return ms is not None and (ms <= 0 or ms > LONG_WAIT_SECONDS * 1000)


def claude_task_background_disabled() -> bool:
    """True when Claude Code's environment keeps accepted MCP tasks in the foreground."""
    if (
        _env_truthy("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS")
        or _env_truthy("DISABLE_MCP_TASK_BACKGROUND")
        or _env_truthy("CLAUDE_CODE_DISABLE_MCP_TASK_BACKGROUND")
    ):
        return True
    ms = _claude_auto_background_ms()
    return ms is not None and ms <= 0


@dataclass(frozen=True)
class AgyWaitConfig:
    """Observed AgentNave MCP server wait settings in Antigravity's mcp_config.json."""

    background_always: bool = False
    long_timeout_ready: bool = False


def _agy_timeout_sufficient(raw: object) -> bool:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return False
    value = float(raw)
    return math.isfinite(value) and (value == -1.0 or value >= AGY_LONG_WAIT_MIN_TIMEOUT_SECONDS)


def _agy_mcp_config_paths(env: Mapping[str, str], cwd: Path | None) -> tuple[Path, ...]:
    gemini_home = env.get("GEMINI_HOME", "").strip()
    if gemini_home:
        user_config = Path(gemini_home).expanduser() / "config" / "mcp_config.json"
    else:
        home = env.get("HOME") or env.get("USERPROFILE")
        base = Path(home).expanduser() if home else Path.home()
        user_config = base / ".gemini" / "config" / "mcp_config.json"
    candidates = [user_config]
    if cwd is not None:
        candidates.append(cwd / ".agents" / "mcp_config.json")
        candidates.append(cwd / ".gemini" / "mcp_config.json")
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return tuple(unique)


def _antigravity_host_process_state(
    *,
    parent_pid: int | None = None,
    read_parent: Callable[[int], int] = read_process_parent,
    read_executable: Callable[[int], str] = read_process_executable,
    read_argv: Callable[[int], Sequence[str]] = read_process_argv,
    read_started: Callable[[int], float] = read_process_started,
) -> tuple[bool, float | None]:
    """Return `(is_antigravity_host, started_at)`.

    Returns `(False, None)` when the parent chain is not an Antigravity process (e.g. unit tests).
    Returns `(True, None)` when an Antigravity host process is detected but its start time cannot
    be read, so callers fail closed to 270s instead of bypassing the stale-config guard.
    """
    found = _find_host_process_with_pid(
        os.getppid() if parent_pid is None else parent_pid,
        read_parent,
        read_executable,
        read_argv,
    )
    if found is None:
        return False, None
    host_pid, executable, _argv = found
    path = Path(executable)
    parts_lower = [part.lower() for part in path.parts]
    is_agy_cli = WATCH_CLI_RULES["antigravity"].basename_pattern.fullmatch(path.name) is not None
    is_agy_app = len(parts_lower) >= 5 and parts_lower[-5:] == [
        "antigravity.app",
        "contents",
        "resources",
        "bin",
        "language_server",
    ]
    if not (is_agy_cli or is_agy_app):
        return False, None
    try:
        return True, read_started(host_pid)
    except (OSError, ValueError):
        return True, None


def _higher_override_changed_after(higher_paths: Sequence[Path], started: float) -> bool:
    """Detect whether a higher-precedence config file or its directory changed after host startup
    (removing the `agentnave` entry, deleting `mcp_config.json`, or removing `.gemini`/`.agents`)."""
    for path in higher_paths:
        target: Path | None = None
        if path.exists():
            target = path
        elif path.parent.exists():
            target = path.parent
        elif path.parent.parent.exists():
            target = path.parent.parent
        if target is None:
            continue
        try:
            if target.stat().st_mtime > started:
                return True
        except OSError:
            return True
    return False


def read_agy_wait_config(
    env: Mapping[str, str] | None = None,
    *,
    cwd: Path | None = None,
    host_started_at: float | None = None,
    host_state: Callable[[], tuple[bool, float | None]] | None = None,
) -> AgyWaitConfig:
    """Inspect Antigravity's mcp_config.json layers for AgentNave's wait settings.

    Fails closed on missing, unreadable, or malformed config files. When the effective config file
    was modified after the running Antigravity host process started (or a higher-precedence config
    directory changed after startup, or the detected host's start time cannot be read),
    `long_timeout_ready` falls back to False (270s) because Antigravity does not hot-reload
    `timeoutSeconds` for an already connected MCP server (ADR-0114 2026-12-15 revision).
    """
    source = os.environ if env is None else env
    if cwd is None:
        try:
            resolved_cwd: Path | None = Path.cwd()
        except OSError:
            resolved_cwd = None
    else:
        resolved_cwd = cwd
    paths = _agy_mcp_config_paths(source, resolved_cwd)
    effective_entry: dict[str, Any] | None = None
    effective_index: int | None = None
    for index, path in enumerate(paths):
        if not path.exists():
            continue
        try:
            raw: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return AgyWaitConfig()
        if not isinstance(raw, dict):
            return AgyWaitConfig()
        root_obj = cast(dict[str, Any], raw)
        servers: object = root_obj.get("mcpServers")
        if servers is None:
            continue
        if not isinstance(servers, dict):
            return AgyWaitConfig()
        servers_obj = cast(dict[str, Any], servers)
        if "agentnave" in servers_obj:
            entry_val: object = servers_obj["agentnave"]
            effective_entry = (
                cast(dict[str, Any], entry_val) if isinstance(entry_val, dict) else None
            )
            effective_index = index
    if effective_entry is None or effective_index is None:
        return AgyWaitConfig()
    effective_path = paths[effective_index]
    tools_val: object = effective_entry.get("tools")
    tools_obj = cast(dict[str, Any], tools_val) if isinstance(tools_val, dict) else None
    wait_val: object = tools_obj.get("wait") if tools_obj is not None else None
    wait_obj = cast(dict[str, Any], wait_val) if isinstance(wait_val, dict) else None
    background_always = wait_obj is not None and wait_obj.get("background") == "always"
    if not background_always:
        return AgyWaitConfig()
    raw_timeout: object = (
        wait_obj.get("timeoutSeconds")
        if wait_obj is not None and "timeoutSeconds" in wait_obj
        else effective_entry.get("timeoutSeconds")
    )
    timeout_ok = _agy_timeout_sufficient(raw_timeout)
    if timeout_ok:
        if host_started_at is not None:
            is_agy_host, started = True, host_started_at
        elif host_state is not None:
            is_agy_host, started = host_state()
        elif env is None:
            is_agy_host, started = _antigravity_host_process_state()
        else:
            is_agy_host, started = False, None
        if is_agy_host:
            if started is None:
                timeout_ok = False
            else:
                try:
                    config_mtime = effective_path.stat().st_mtime
                except OSError:
                    timeout_ok = False
                else:
                    if config_mtime > started or _higher_override_changed_after(
                        paths[effective_index + 1 :], started
                    ):
                        timeout_ok = False
    return AgyWaitConfig(
        background_always=True,
        long_timeout_ready=timeout_ok,
    )


def _is_wrapper_executable(executable: str) -> bool:
    name = Path(executable).name.lower()
    return name in _WRAPPER_NAMES or _PYTHON_NAME.fullmatch(name) is not None


def _parse_version(raw: str) -> tuple[int, ...] | None:
    match = _VERSION_RE.search(raw)
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


_CODEBUDDY_TOOLCHAIN_HOMES: tuple[tuple[str, str], ...] = (
    ("VOLTA_HOME", ".volta"),
    ("ASDF_DATA_DIR", ".asdf"),
    ("MISE_DATA_DIR", ".local/share/mise"),
    ("FNM_DIR", ".local/share/fnm"),
)

_CODEBUDDY_STRIPPED_ENV_KEYS = frozenset(
    {
        "HOMEDRIVE",
        "HOMEPATH",
        "CODEBUDDY_DATA_ROOT",
        "CODEBUDDY_AUTH_FILE_PATH",
        "CODEBUDDY_AUTH_TOKEN",
        "CODEBUDDY_API_KEY",
        "CODEBUDDY_AUTH_SNAPSHOT_PATH",
        "CODEBUDDY_AUTH_SESSION_FILE_DESCRIPTOR",
        "CODEBUDDY_API_KEY_FILE_DESCRIPTOR",
        "CODEBUDDY_AUTH_TOKEN_FILE_DESCRIPTOR",
    }
)


def _is_codebuddy_executable(executable: str) -> bool:
    name = Path(executable).name
    stem = Path(name).stem if name.lower().endswith((".exe", ".cmd", ".bat")) else name
    return WATCH_CLI_RULES["codebuddy"].basename_pattern.fullmatch(stem) is not None


def _codebuddy_probe_env(base_env: Mapping[str, str], isolated: Path) -> dict[str, str]:
    env = {k: v for k, v in base_env.items() if k.upper() not in _CODEBUDDY_STRIPPED_ENV_KEYS}
    real_home = Path.home()
    for var, rel in _CODEBUDDY_TOOLCHAIN_HOMES:
        if env.get(var):
            continue
        candidate = real_home / rel
        if candidate.is_dir():
            env[var] = str(candidate)
    if not env.get("MISE_CONFIG_DIR"):
        xdg_config = (
            Path(env["XDG_CONFIG_HOME"]) if env.get("XDG_CONFIG_HOME") else real_home / ".config"
        )
        mise_cfg = xdg_config / "mise"
        if mise_cfg.is_dir():
            env["MISE_CONFIG_DIR"] = str(mise_cfg)
    if (real_home / ".asdf").is_dir() or env.get("ASDF_DATA_DIR"):
        for name in (".tool-versions", ".asdfrc"):
            src = real_home / name
            try:
                if src.is_file() and src.stat().st_size <= 1024 * 1024:
                    (isolated / name).write_bytes(src.read_bytes())
            except OSError:
                pass
    config_dir = isolated / ".codebuddy"
    config_dir.mkdir(parents=True, exist_ok=True)
    env.update(
        {
            "HOME": str(isolated),
            "USERPROFILE": str(isolated),
            "XDG_DATA_HOME": str(isolated / "xdg-data"),
            "XDG_CONFIG_HOME": str(isolated / "xdg-config"),
            "APPDATA": str(isolated / "appdata"),
            "LOCALAPPDATA": str(isolated / "localappdata"),
            "CODEBUDDY_CONFIG_DIR": str(config_dir),
        }
    )
    return env


def _read_cli_version(executable: str) -> str | None:
    base_env = without_worker_channel(os.environ)
    try:
        if _is_codebuddy_executable(executable):
            with tempfile.TemporaryDirectory(
                prefix="agentnave-codebuddy-probe-",
                ignore_cleanup_errors=True,
            ) as tmp:
                completed = subprocess.run(
                    [executable, "--version"],
                    env=_codebuddy_probe_env(base_env, Path(tmp)),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=VERSION_PROBE_TIMEOUT_SECONDS,
                    check=False,
                )
        else:
            completed = subprocess.run(
                [executable, "--version"],
                env=base_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=VERSION_PROBE_TIMEOUT_SECONDS,
                check=False,
            )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout or completed.stderr


_JS_WRAPPER_NAMES = frozenset({"node", "bun", "deno"})
_DSH_JOBS_OR_DELIVERY_RE = re.compile(r"\b(?:dsh-jobs|completionDelivery)\b", re.IGNORECASE)


def _macos_app_bundle_root(executable: str) -> Path | None:
    """Return `<App>.app` root for an executable under `<App>.app/Contents/...`, or None."""
    path = Path(executable)
    parts_lower = [part.lower() for part in path.parts]
    for index in range(len(parts_lower) - 1, 0, -1):
        if parts_lower[index] == "contents" and parts_lower[index - 1].endswith(".app"):
            return Path(*path.parts[:index])
    return None


def _read_macos_app_bundle_version(executable: str) -> str | None:
    """Read CFBundleShortVersionString from <App>.app/Contents/Info.plist without spawning GUI."""
    bundle = _macos_app_bundle_root(executable)
    if bundle is None:
        return None
    plist_path = bundle / "Contents" / "Info.plist"
    try:
        data: object = plistlib.loads(plist_path.read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError):
        return None
    if not isinstance(data, dict):
        return None
    plist_obj = cast(dict[str, Any], data)
    version: object = plist_obj.get("CFBundleShortVersionString")
    return version if isinstance(version, str) and version.strip() else None


def _deepseek_jobs_notifications_enabled(
    args: Sequence[str], env: Mapping[str, str] | None = None
) -> bool:
    """Conservatively verify DeepSeek Harness desktop has no patch altering dsh-jobs or
    completionDelivery (fails closed on unreadable patch files or any unknown jobs patch)."""
    source = os.environ if env is None else env
    dsh_home_raw = source.get("DSH_HOME", "").strip()
    if dsh_home_raw:
        dsh_home = Path(dsh_home_raw).expanduser()
    else:
        home = source.get("HOME") or source.get("USERPROFILE")
        dsh_home = (Path(home).expanduser() if home else Path.home()) / ".dsh"
    candidates: list[Path] = [
        dsh_home / "cordis.patch.yml",
        dsh_home / "profiles" / "desktop" / "cordis.patch.yml",
    ]
    for arg in args:
        normalized = arg.replace("\\", "/").rstrip("/")
        if normalized.endswith("/profiles/desktop") or normalized == "profiles/desktop":
            candidates.append(Path(arg) / "cordis.patch.yml")
    seen: set[Path] = set()
    for path in candidates:
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen or not path.exists():
            continue
        seen.add(key)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        if _DSH_JOBS_OR_DELIVERY_RE.search(text):
            return False
    return True


def _find_host_process_with_pid(
    parent_pid: int,
    read_parent: Callable[[int], int],
    read_executable: Callable[[int], str],
    read_argv: Callable[[int], Sequence[str]],
    *,
    js_script_pattern: re.Pattern[str] | None = None,
) -> tuple[int, str, tuple[str, ...]] | None:
    """Walk up the parent chain, skipping relay/shell/runtime wrappers, to the host binary."""
    seen: set[int] = set()
    pid = parent_pid
    for _ in range(32):
        if pid <= 1 or pid in seen:
            break
        seen.add(pid)
        try:
            executable = read_executable(pid)
        except (OSError, ValueError):
            executable = ""
        if executable:
            name = Path(executable).name.lower()
            if js_script_pattern is not None and name in _JS_WRAPPER_NAMES:
                try:
                    argv = tuple(read_argv(pid))
                except (OSError, ValueError):
                    return None
                if len(argv) >= 2 and js_script_pattern.fullmatch(Path(argv[1]).name) is not None:
                    return pid, argv[1], argv[1:]
            if not _is_wrapper_executable(executable):
                try:
                    argv = tuple(read_argv(pid))
                except (OSError, ValueError):
                    return None
                return pid, executable, argv
        try:
            pid = read_parent(pid)
        except (OSError, ValueError):
            break
    return None


def _probe_antigravity_desktop_app(
    *,
    host_pid: int,
    executable: str,
    argv: Sequence[str],
    read_parent: Callable[[int], int],
    read_executable: Callable[[int], str],
    read_version: Callable[[str], str | None] | None,
    effective_platform: str,
) -> bool:
    """Verify macOS Antigravity.app >= 2.40.1 hub desktop process chain (ADR-0114 2026-12-15)."""
    if effective_platform != "darwin":
        return False
    path = Path(executable)
    parts_lower = [part.lower() for part in path.parts]
    if len(parts_lower) < 5 or parts_lower[-5:] != [
        "antigravity.app",
        "contents",
        "resources",
        "bin",
        "language_server",
    ]:
        return False
    args = argv[1:]
    if not _has_rejected_pair(args, (("--subclient_type", "hub"),)):
        return False
    bundle = _macos_app_bundle_root(executable)
    if bundle is None:
        return False
    try:
        app_pid = read_parent(host_pid)
        if app_pid <= 1:
            return False
        app_exe = read_executable(app_pid)
    except (OSError, ValueError):
        return False
    app_path = Path(app_exe)
    app_parts = app_path.parts
    bundle_parts = bundle.parts
    if len(app_parts) != len(bundle_parts) + 3 or app_parts[: len(bundle_parts)] != bundle_parts:
        return False
    if [part.lower() for part in app_parts[len(bundle_parts) :]] != [
        "contents",
        "macos",
        "antigravity",
    ]:
        return False
    version_reader = _read_macos_app_bundle_version if read_version is None else read_version
    raw_version = version_reader(app_exe)
    if not raw_version:
        return False
    version = _parse_version(raw_version)
    return version is not None and version >= ANTIGRAVITY_DESKTOP_MIN_VERSION


def _started_by_claude_desktop(
    service_parent: int,
    host_pid: int,
    read_parent: Callable[[int], int],
    read_executable: Callable[[int], str],
) -> bool:
    """Whether Claude.app itself started this Claude Code, directly or through its `disclaimer`.

    CLAUDE_CODE_ENTRYPOINT=claude-desktop alone proves nothing: a `claude -p` or SDK run started
    from a desktop session's shell inherits it, and the app passes its arguments by environment.
    So neither a shell nor a JS runtime (which may be that run) may sit below the session either.
    Names are case-sensitive, since Claude Code's own bundle is `claude.app/Contents/MacOS/claude`.
    """
    try:
        pid = service_parent
        while pid != host_pid:
            name = Path(read_executable(pid)).name.lower()
            if name not in _SERVICE_LAUNCHERS and _PYTHON_NAME.fullmatch(name) is None:
                return False
            pid = read_parent(pid)
        pid = read_parent(host_pid)
        parts = Path(read_executable(pid)).parts
        if parts[-4:] == ("Claude.app", "Contents", "Helpers", "disclaimer"):
            bundle = parts[:-3]
            parts = Path(read_executable(read_parent(pid))).parts
            if parts[:-3] != bundle:
                return False
    except (OSError, ValueError):
        return False
    return parts[-4:] == ("Claude.app", "Contents", "MacOS", "Claude")


def _has_rejected_pair(args: Sequence[str], pairs: tuple[tuple[str, str], ...]) -> bool:
    for index, arg in enumerate(args):
        for flag, value in pairs:
            if arg == f"{flag}={value}":
                return True
            if arg == flag and index + 1 < len(args) and args[index + 1] == value:
                return True
    return False


def _has_non_interactive_args(
    args: Sequence[str], flags: frozenset[str], subcommands: frozenset[str]
) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg in flags or any(arg.startswith(f"{flag}=") for flag in flags):
            return True
        if subcommands and arg in subcommands:
            return True
    return False


def probe_watch_host_cli(
    host_name: str,
    *,
    parent_pid: int | None = None,
    read_parent: Callable[[int], int] = read_process_parent,
    read_executable: Callable[[int], str] = read_process_executable,
    read_argv: Callable[[int], Sequence[str]] = read_process_argv,
    read_version: Callable[[str], str | None] | None = None,
    platform: str | None = None,
    allow_acp: bool = False,
) -> bool:
    """Verify via parent executable path, argv, and version that the calling host
    is an interactive CLI / desktop host version that self-wakes on background commands (ADR-0114).

    `allow_acp` accepts the `acp` subcommand T3 Code starts Antigravity with (ADR-0121).

    Never short-circuited by AGENTNAVE_HOST; fails closed on Windows, unreadable ancestors,
    unverified GUI apps, non-interactive flags/subcommands, disabled backgrounding, or unverified
    versions.
    """
    rule = WATCH_CLI_RULES.get(host_name)
    if rule is None:
        return False
    effective_platform = sys.platform if platform is None else platform
    if effective_platform == "win32":
        return False
    if host_name in ("deepseek", "claude") and effective_platform != "darwin":
        return False
    if host_name == "codebuddy" and (
        _env_truthy("DISABLE_BACKGROUND_TASKS")
        or _env_truthy("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS")
        or os.environ.get("AGENTNAVE_HOST_APP", "").strip().lower() == "workbuddy"
    ):
        return False
    found = _find_host_process_with_pid(
        os.getppid() if parent_pid is None else parent_pid,
        read_parent,
        read_executable,
        read_argv,
        js_script_pattern=rule.basename_pattern if rule.allow_js_wrapper else None,
    )
    if found is None:
        return False
    host_pid, executable, argv = found
    if (
        host_name == "antigravity"
        and not allow_acp
        and _probe_antigravity_desktop_app(
            host_pid=host_pid,
            executable=executable,
            argv=argv,
            read_parent=read_parent,
            read_executable=read_executable,
            read_version=read_version,
            effective_platform=effective_platform,
        )
    ):
        return True
    path = Path(executable)
    parts_lower = [part.lower() for part in path.parts]
    if any(part in rule.reject_path_parts for part in parts_lower):
        return False
    args = argv[1:]
    if _has_rejected_pair(args, rule.reject_argv_pairs):
        return False
    if rule.basename_pattern.fullmatch(path.name) is None:
        return False
    subcommands = (
        rule.non_interactive_subcommands - {"acp"}
        if allow_acp
        else rule.non_interactive_subcommands
    )
    if _has_non_interactive_args(args, rule.non_interactive_flags, subcommands):
        return False
    if host_name == "claude" and not _started_by_claude_desktop(
        os.getppid() if parent_pid is None else parent_pid,
        host_pid,
        read_parent,
        read_executable,
    ):
        return False
    if host_name == "deepseek":
        if not (
            "deepseek harness.app" in parts_lower
            and "contents" in parts_lower
            and "macos" in parts_lower
        ):
            return False
        normalized_args = [arg.replace("\\", "/") for arg in args]
        has_desktop_host = any("@deepseek-ai/dsh-desktop-host" in arg for arg in normalized_args)
        has_desktop_profile = any("profiles/desktop" in arg for arg in normalized_args)
        if not (has_desktop_host and has_desktop_profile):
            return False
        if not _deepseek_jobs_notifications_enabled(args):
            return False
    version_reader = (
        read_version
        if read_version is not None
        else (
            _read_macos_app_bundle_version
            if host_name in ("deepseek", "claude")
            else _read_cli_version
        )
    )
    raw_version = version_reader(executable)
    if not raw_version:
        return False
    version = _parse_version(raw_version)
    return version is not None and version >= rule.min_version


def watch_host_cli_supported(host_name: str, *, allow_acp: bool = False) -> bool:
    """Lazily probe once per server process whether `host_name` supports inbox_watch."""
    if host_name not in WATCH_CLI_RULES:
        return False
    key = f"{host_name}:acp" if allow_acp else host_name
    cached = _WATCH_HOST_CACHE.get(key)
    if cached is not None:
        return cached
    result = probe_watch_host_cli(host_name, allow_acp=allow_acp)
    _WATCH_HOST_CACHE[key] = result
    return result


def t3_watch_host_cli_supported(host_name: str) -> bool:
    """The same probe for a CLI T3 Code runs over ACP (ADR-0121)."""
    return watch_host_cli_supported(host_name, allow_acp=True)


def long_wait_enabled_for_host(
    host: Host,
    *,
    watch_supported: Callable[[str], bool] = watch_host_cli_supported,
    agy_config: Callable[[], AgyWaitConfig] = read_agy_wait_config,
    t3_mode: str = "none",
) -> bool:
    """1500s waits only where the host reliably backgrounds long waits and allows the window:
    - Claude Code terminal interactive session with auto-backgrounding enabled (ADR-0082, ADR-0114)
    - Non-T3 interactive agy CLI with tools.wait.background="always" and sufficient timeoutSeconds
      (ADR-0114)
    """
    if t3_mode != "none":
        return False
    if host.name == "claude":
        return (
            os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "cli" and not claude_background_disabled()
        )
    if host.name == "antigravity":
        return watch_supported("antigravity") and agy_config().long_timeout_ready
    return False


def watch_command(
    root: Path, pid: int, started_at: float, boss_key: str, *, gather: bool = False
) -> str:
    """Format the verbatim read-only inbox_watch command for this server instance; `gather`
    keeps the watch waiting for the whole batch (ADR-0007 2026-12-14 revision)."""
    prepare_watch_lock(root, pid, boss_key)
    argv = [
        sys.executable,
        "-I",
        "-m",
        "agentnave.inbox_watch",
        str(root),
        str(pid),
        f"{started_at:.6f}",
        boss_key,
    ]
    if gather:
        argv.append("--gather")
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def uses_background_watch(
    host: Host,
    *,
    t3_active: bool = False,
    watch_supported: Callable[[str], bool] = watch_host_cli_supported,
    tasks: bool = False,
) -> bool:
    """Whether this non-T3 host self-wakes via a background `inbox_watch` command (ADR-0114).

    The Claude desktop app does so only for a request that does not declare MCP Tasks (`tasks`),
    as its waits otherwise run as tasks (ADR-0131).
    """
    if host.name == "claude" and (
        tasks
        or os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "claude-desktop"
        or claude_task_background_disabled()
    ):
        return False
    return (
        not t3_active
        and host.name != "antigravity"
        and host.name in WATCH_CLI_RULES
        and watch_supported(host.name)
    )


def uses_agy_background_wait(
    host: Host,
    *,
    t3_active: bool = False,
    watch_supported: Callable[[str], bool] = watch_host_cli_supported,
    agy_config: Callable[[], AgyWaitConfig] = read_agy_wait_config,
) -> bool:
    """Whether this non-T3 Antigravity host backgrounds MCP `wait` via config (ADR-0114)."""
    return (
        not t3_active
        and host.name == "antigravity"
        and watch_supported("antigravity")
        and agy_config().background_always
    )


def _watch_outcomes(*, gather: bool = False) -> str:
    collect = "wait(wait_seconds=0, gather=true)" if gather else "wait(wait_seconds=0)"
    fallback = "a blocking wait(gather=true)" if gather else "a blocking wait"
    return (
        "The watch command only signals readiness and never collects results. "
        f"On `ready` or `expired`, call inbox {collect} with the same "
        "manager_session_id to collect results and handle any follow_up (if work remains pending, "
        "follow its next; do not re-dispatch or start duplicate waits); on "
        f"`already_watching` or `all_done`, end this turn; on `watch_unavailable`, fall back to "
        f"{fallback} instead of ending your turn; on `service_gone`, an unexpected/non-zero "
        "exit, or if results were already collected when notified, check this connection with "
        "wait(wait_seconds=0) or list without re-dispatching."
    )


def watch_guidance(
    command: str,
    *,
    cli: WatchHostName,
    again: bool = False,
    gather: bool = False,
) -> str:
    outcomes = _watch_outcomes(gather=gather)
    fallback = "a blocking wait(gather=true)" if gather else "a blocking wait"
    if cli == "grok":
        body = (
            "run this command verbatim via run_terminal_command with block_until_ms: 0 so it "
            f"moves to the background immediately (do not call a blocking wait): {command}. "
            "When it exits, handle its output immediately; if the tool is rejected, fails, or "
            f"cannot run in the background, fall back to {fallback} instead of ending your turn. "
            f"{outcomes}"
        )
    elif cli in ("codebuddy", "claude"):
        body = (
            "run this command verbatim via Bash with run_in_background=true (do not call a "
            f"blocking wait): {command}. Only end your turn after Bash confirms it started in "
            "the background. If it returns immediately in the foreground, handle its output right "
            "away; if the tool is rejected, fails, or cannot run in the background, fall back to "
            f"{fallback} instead of ending your turn. {outcomes}"
        )
    elif cli == "deepseek":
        body = (
            "run this command verbatim via bash with run_in_background=true (do not call a "
            f"blocking wait, and do not poll or call job_output): {command}. Only end your turn "
            "after bash confirms it started in the background. If it returns immediately in the "
            "foreground, handle its output right away; if the tool is rejected, fails, or cannot "
            f"run in the background, fall back to {fallback} instead of ending your turn. "
            f"{outcomes}"
        )
    else:
        raise ValueError(f"Unsupported watch CLI: {cli!r}")
    if again:
        return (
            "Still pending: reply to any new user message first, and handle any prompt_pending, "
            f"worker_ask_pending, or review_needed, then {body}"
        )
    return body[0].upper() + body[1:]


def t3_watch_guidance(
    command: str,
    *,
    host_name: Literal["claude", "codex", "antigravity"],
    again: bool = False,
    gather: bool = False,
) -> str:
    """Background inbox_watch guidance for Claude, Codex and Antigravity main threads in T3 Code
    (ADR-0121)."""
    outcomes = _watch_outcomes(gather=gather)
    early_return = (
        "If it returns early (for example on a stall reminder, prompt_pending, or review_needed), "
        "handle that update and start the watch command again while work remains pending."
    )
    if host_name == "claude":
        body = (
            "run this command verbatim with Bash (run_in_background=true, timeout=7200000; do not "
            f"call a blocking wait): {command}. Then call t3-code's t3_background_wait with its "
            "returned task ID and end your turn — T3 will wake you when the command exits. "
            f"{early_return} {outcomes}"
        )
    elif host_name == "antigravity":
        body = (
            "run this command verbatim via run_command with WaitMsBeforeAsync=500 so it moves to "
            "the background immediately (do not call a blocking wait, poll, or call t3-code's "
            f"t3_background_wait): {command}. Then end your turn — Antigravity notifies you when "
            "the command exits. If it returns in the foreground within that time, handle its "
            f"output immediately. {early_return} {outcomes}"
        )
    else:
        body = (
            "run this command verbatim in a background terminal and end your turn without polling "
            f"(do not call a blocking wait): {command}. T3 will wake you when the command exits. "
            f"{early_return} {outcomes}"
        )
    if again:
        return (
            "Still pending: reply to any new user message first, and handle any prompt_pending, "
            f"worker_ask_pending, or review_needed, then {body}"
        )
    return body[0].upper() + body[1:]


def wait_guidance_mode(
    host: Host,
    *,
    watch_supported: Callable[[str], bool] = watch_host_cli_supported,
    agy_config: Callable[[], AgyWaitConfig] = read_agy_wait_config,
    t3_main: bool = False,
    t3_mode: str = "none",
    t3_watch_supported: Callable[[str], bool] = t3_watch_host_cli_supported,
    tasks: bool = False,
) -> str:
    """Identify the active wait guidance mode for per-session repeat tracking."""
    t3_active = t3_main or t3_mode != "none"
    if tasks:
        if host.name == "claude" and claude_task_background_disabled():
            return "task_foreground"
        if host.name == "codex" and not t3_active:
            return "codex_task"
        return "task"
    if (
        t3_main
        and host.name in ("claude", "codex", "antigravity")
        and (host.name != "antigravity" or t3_watch_supported("antigravity"))
    ):
        return f"t3_watch:{host.name}"
    if host.name == "claude" and os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "cli":
        return "claude_short" if claude_background_disabled() else "claude_long"
    if host.name == "antigravity":
        if uses_agy_background_wait(
            host,
            t3_active=t3_active,
            watch_supported=watch_supported,
            agy_config=agy_config,
        ):
            return "agy"
        return "default"
    if host.name is not None and uses_background_watch(
        host, t3_active=t3_active, watch_supported=watch_supported
    ):
        return f"watch:{host.name}"
    if host.name == "codex":
        return "codex"
    return "default"


def build_wait_guidance(
    host: Host,
    *,
    root: Path,
    pid: int,
    started_at: float,
    boss_key: str | None = None,
    again: bool = False,
    short: bool = False,
    watch_supported: Callable[[str], bool] = watch_host_cli_supported,
    agy_config: Callable[[], AgyWaitConfig] = read_agy_wait_config,
    t3_main: bool = False,
    t3_mode: str = "none",
    t3_watch_supported: Callable[[str], bool] = t3_watch_host_cli_supported,
    tasks: bool = False,
    gather: bool = False,
) -> str:
    """Select receipt `next` text (see _host_wait_guidance); with `gather` the next wait keeps
    waiting for the whole batch: the watch command carries --gather, a tool wait the note."""
    text = _host_wait_guidance(
        host,
        root=root,
        pid=pid,
        started_at=started_at,
        boss_key=boss_key,
        again=again,
        short=short,
        watch_supported=watch_supported,
        agy_config=agy_config,
        t3_main=t3_main,
        t3_mode=t3_mode,
        t3_watch_supported=t3_watch_supported,
        tasks=tasks,
        gather=gather,
    )
    if gather and "--gather" not in text:
        note = GATHER_NOTE_SHORT if (again and short) else GATHER_NOTE
        return f"{text} {note}"
    return text


def _host_wait_guidance(
    host: Host,
    *,
    root: Path,
    pid: int,
    started_at: float,
    boss_key: str | None = None,
    again: bool = False,
    short: bool = False,
    watch_supported: Callable[[str], bool] = watch_host_cli_supported,
    agy_config: Callable[[], AgyWaitConfig] = read_agy_wait_config,
    t3_main: bool = False,
    t3_mode: str = "none",
    t3_watch_supported: Callable[[str], bool] = t3_watch_host_cli_supported,
    tasks: bool = False,
    gather: bool = False,
) -> str:
    """Select receipt `next` text according to host self-wake capabilities (ADR-0114, ADR-0121);
    `tasks` marks a request that accepts MCP Tasks (ADR-0131)."""
    t3_active = t3_main or t3_mode != "none"
    if tasks:
        if host.name == "claude" and claude_task_background_disabled():
            if not again:
                return TASK_FOREGROUND_WAIT_NEXT
            return TASK_FOREGROUND_WAIT_AGAIN_SHORT if short else TASK_FOREGROUND_WAIT_AGAIN
        if host.name == "codex" and not t3_active:
            if not again:
                return CODEX_TASK_WAIT_NEXT
            return CODEX_TASK_WAIT_AGAIN_SHORT if short else CODEX_TASK_WAIT_AGAIN
        if not again:
            return TASK_WAIT_NEXT
        return TASK_WAIT_AGAIN_SHORT if short else TASK_WAIT_AGAIN
    # Antigravity self-wakes only on versions that background run_command; older ones wait.
    if (
        t3_main
        and boss_key is not None
        and host.name in ("claude", "codex", "antigravity")
        and (host.name != "antigravity" or t3_watch_supported("antigravity"))
    ):
        cmd = watch_command(root, pid, started_at, boss_key, gather=gather)
        return t3_watch_guidance(cmd, host_name=host.name, again=again, gather=gather)
    if host.name == "claude" and os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "cli":
        if claude_background_disabled():
            if not again:
                return CLAUDE_SHORT_WAIT_NEXT
            return CLAUDE_SHORT_WAIT_AGAIN_SHORT if short else CLAUDE_SHORT_WAIT_AGAIN
        if not again:
            return CLAUDE_LONG_WAIT_NEXT
        return CLAUDE_LONG_WAIT_AGAIN_SHORT if short else CLAUDE_LONG_WAIT_AGAIN
    if host.name == "antigravity":
        if uses_agy_background_wait(
            host,
            t3_active=t3_active,
            watch_supported=watch_supported,
            agy_config=agy_config,
        ):
            if not again:
                return AGY_WAIT_NEXT
            return AGY_WAIT_AGAIN_SHORT if short else AGY_WAIT_AGAIN
        if not again:
            return WAIT_NEXT
        return WAIT_AGAIN_SHORT if short else WAIT_AGAIN
    if host.name is not None and uses_background_watch(
        host, t3_active=t3_active, watch_supported=watch_supported
    ):
        rule = WATCH_CLI_RULES[host.name]
        if boss_key is not None:
            cmd = watch_command(root, pid, started_at, boss_key, gather=gather)
            return watch_guidance(cmd, cli=rule.host_name, again=again, gather=gather)
        if not again:
            return WAIT_NEXT
        return WAIT_AGAIN_SHORT if short else WAIT_AGAIN
    if host.name == "codex":
        if not again:
            return CODEX_WAIT_NEXT
        return CODEX_WAIT_AGAIN_SHORT if short else CODEX_WAIT_AGAIN
    if not again:
        return WAIT_NEXT
    return WAIT_AGAIN_SHORT if short else WAIT_AGAIN
