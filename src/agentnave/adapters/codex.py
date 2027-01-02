"""Transparent Codex CLI adapter."""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import shutil
import sys
from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from stat import S_IMODE, S_ISDIR, S_ISLNK, S_ISREG
from typing import cast

from agentnave.adapters import codex_models
from agentnave.adapters.base import (
    FAST_OPTION,
    AdapterHooks,
    ParsedProviderResult,
    PreparedCommand,
    SteerAck,
    UsageQuery,
    brief,
    clean_model,
    encode_steer_frame,
    error_summary,
    failure_status,
    fast_option,
    listed_spelling,
    object_dict,
    parse_json_lines,
    parse_json_object,
    parse_steer_ack_event,
    provider_bin_dirs,
    resolve_executable,
    session_field,
)
from agentnave.adapters.quota_reset import parse_reset
from agentnave.adapters.usage_reset import CODEX_REQUESTS, codex_answered, codex_output_reset
from agentnave.models import (
    InvocationRequest,
    InvocationStatus,
    ProviderActivity,
    ProviderOption,
    TokenUsage,
    token_usage,
)
from agentnave.timeline import Update

_DESKTOP_CODEX_PATHS = (
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    "~/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    "/Applications/Codex.app/Contents/Resources/codex",
    "~/Applications/Codex.app/Contents/Resources/codex",
)

# Windows keeps the CLI in a plugin app-server bundle, and copies it under a content hash.
_WINDOWS_DESKTOP_CODEX_PATHS = (
    "~/.codex/plugins/.plugin-appserver/codex.exe",
    "~/AppData/Local/OpenAI/Codex/bin/*/codex.exe",
)

# Tool items carry full command/tool output; activity sees them, the retained result does not.
_TOOL_ITEM = re.compile(
    rb'"type"\s*:\s*"(?:command_execution|mcp_tool_call|web_search|file_change|reasoning|todo_list)"'
)
_ITEM_EVENT = re.compile(rb'"type"\s*:\s*"item\.(?:started|updated|completed)"')
# Anything that may be a reply or a terminal event is never skipped.
_KEPT_EVENT = re.compile(rb'"type"\s*:\s*"(?:agent_message|turn\.|thread\.|error)')


def _capture_line(line: bytes) -> bytes:
    """Retain only the fields parse() reads, never tool item payloads."""
    event = parse_json_object(line.decode(errors="replace"))
    if event is None:
        return b""
    kind = event.get("type")
    if kind == "thread.started":
        kept: dict[str, object] = {"type": kind, "thread_id": event.get("thread_id")}
    elif kind == "item.completed":
        item = object_dict(event.get("item"))
        if item.get("type") != "agent_message":
            return b""
        message = {key: item[key] for key in ("type", "text", "phase") if key in item}
        kept = {"type": kind, "item": message}
    elif kind == "turn.completed":
        kept = {"type": kind, "usage": event.get("usage")}
    elif kind in ("turn.failed", "error"):
        # parse() falls back from "error" to "message"; an absent key must stay absent.
        kept = {key: event[key] for key in ("type", "error", "message", "usage") if key in event}
    else:
        return b""
    return json.dumps(kept, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def _skip_oversized_line(head: bytes) -> bool:
    # Only a positively identified tool item event may be dropped; anything else fails.
    return (
        _ITEM_EVENT.search(head) is not None
        and _TOOL_ITEM.search(head) is not None
        and _KEPT_EVENT.search(head) is None
    )


def _fixed_permissions(options: Mapping[str, ProviderOption]) -> str | None:
    """The bridge's permission mode when the options alone fix approval, reviewer and sandbox,
    so its process may be kept (ADR-0120); otherwise the app-server resolves them from the
    user's config and the process ends with its turn."""
    if options.get("approve_for_me") is True:
        return "approve-for-me"
    if options.get("dangerously_bypass_approvals_and_sandbox") is True:
        return "bypass"
    return None


def _directory(cwd: Path) -> Path:
    try:
        return cwd.resolve()
    except (OSError, RuntimeError):
        return cwd.absolute()


def _codex_home(cwd: Path, env: Mapping[str, str]) -> Path:
    # A relative CODEX_HOME is taken from the child's working directory, the task's.
    return _directory(cwd) / (env.get("CODEX_HOME") or Path("~/.codex").expanduser())


def model_list_home(cwd: Path) -> Path:
    """Where the Codex a task in `cwd` runs keeps its model list."""
    return _codex_home(cwd, os.environ)


def _globbed(folder: Path, pattern: str, *, follow: bool) -> list[tuple[object, ...]]:
    try:
        paths = sorted(folder.glob(pattern))
    except OSError as exc:
        return [(str(folder), type(exc).__name__)]
    return [_stat(path, follow=follow) for path in paths]


# Codex opens these by name even when a config folder cannot be listed.
_CONFIG_FILES = ("config.toml", "requirements.toml", "managed_config.toml")


def _scanned(folder: Path, pattern: str, *, follow: bool) -> list[tuple[object, ...]]:
    """One folder level's matching entries; a folder that cannot be read is recorded as its
    error, so an empty, a missing and an unreadable folder are told apart (Path.glob would
    swallow a directory PermissionError)."""
    try:
        with os.scandir(folder) as entries:
            paths = sorted(
                folder / entry.name for entry in entries if fnmatch.fnmatch(entry.name, pattern)
            )
    except OSError as exc:
        return [(str(folder), type(exc).__name__)]
    return [_stat(path, follow=follow) for path in paths]


def _launch_inputs(
    cwd: Path,
    executable: str,
    env: Mapping[str, str],
    *,
    mcp_fingerprint: str | None = None,
) -> tuple[object, ...]:
    """What Codex 0.171 reads permissions from for cwd, as types, permission bits, modification
    and change times and sizes (codex-rs/config/src/loader): the Codex executable, every
    top-level `*.toml` of the user, system and project config folders (plus the fixed names Codex
    opens when a folder cannot be listed), the `rules/*.rules` exec policies of each of them
    (codex-rs/core/src/exec_policy.rs), and which ancestors hold the default project root marker
    `.git`; a link is recorded as one, followed for its HEAD, and its target's state is recorded
    too. Cloud-managed config, macOS managed preferences, a registry-set requirements path and
    custom project root markers are not covered."""
    directory = _directory(cwd)
    home = _codex_home(cwd, env)
    if sys.platform == "win32":
        data = env.get("ProgramData") or env.get("PROGRAMDATA") or r"C:\ProgramData"
        system = Path(data, "OpenAI", "Codex")
    else:
        system = Path("/etc/codex")
    ancestors = (directory, *directory.parents)
    found: list[object] = [
        _stat(
            Path(os.path.realpath(shutil.which(executable, path=env.get("PATH")) or executable)),
            follow=True,
        )
    ]
    for folder in (system, home, *(ancestor / ".codex" for ancestor in ancestors)):
        tomls = _scanned(folder, "*.toml", follow=True)
        found.extend(tomls)
        # A folder that can be searched but not listed still lets Codex open known names.
        if (str(folder), "PermissionError") in tomls:
            found.extend(_stat(folder / name, follow=True) for name in _CONFIG_FILES)
        # Codex loads only regular rule files, so a link is told apart from one.
        found.extend(_scanned(folder / "rules", "*.rules", follow=False))
    # The nearest ancestor with a `.git` (a directory needs its HEAD) is the project root.
    for folder in ancestors:
        marker = _stat(folder / ".git", follow=False)
        found.append(marker)
        if marker[1:2] == ("link",):
            # Codex follows a linked `.git` for its HEAD; the target's own state counts too.
            found.append(_stat(folder / ".git", follow=True))
            found.append(_stat(folder / ".git" / "HEAD", follow=True))
        elif marker[1:2] == ("directory",):
            found.append(_stat(folder / ".git" / "HEAD", follow=True))
    found.append(("mcp_bridge", mcp_fingerprint))
    return tuple(found)


def _rollout_state(cwd: Path, env: Mapping[str, str], session_id: str) -> tuple[object, ...]:
    """The session's rollout files (`sessions/YYYY/MM/DD/rollout-<time>-<id>*.jsonl` and their
    archived copies, codex-rs/rollout/src/recorder.rs): any other process continuing the
    session writes to them."""
    home = _codex_home(cwd, env)
    name = f"rollout-*-{glob.escape(session_id)}*"
    return (
        *_globbed(home / "sessions", f"*/*/*/{name}", follow=True),
        *_globbed(home / "archived_sessions", name, follow=True),
    )


def _stat(path: Path, *, follow: bool) -> tuple[object, ...]:
    """The file's type, permissions, modification and change times and size; a path that cannot
    be read (missing, not permitted) is recorded with its error, and never stops a dispatch."""
    try:
        stat = path.stat() if follow else path.lstat()
    except OSError as exc:
        return (str(path), type(exc).__name__)
    mode = stat.st_mode
    kind = (
        "link"
        if S_ISLNK(mode)
        else "file"
        if S_ISREG(mode)
        else "directory"
        if S_ISDIR(mode)
        else "other"
    )
    return (
        str(path),
        kind,
        S_IMODE(mode),
        stat.st_mtime_ns,
        stat.st_ctime_ns,
        stat.st_size,
    )


def _source() -> str | None:
    # Import here because members validates providers through the adapter registry.
    from agentnave.members import read_members

    document = read_members()
    cli = document.clis.get("codex") if document else None
    return cli.executable_source if cli else None


def _standalone_executable() -> str | None:
    bundled = {os.path.normcase(os.path.realpath(path)) for path in _bundled_paths()}
    directories = os.get_exec_path() + provider_bin_dirs()
    for directory in directories:
        found = shutil.which("codex", path=directory)
        if found and not _is_desktop_path(found, bundled):
            return os.path.abspath(found)
    return None


def _is_desktop_path(path: str, bundled: set[str]) -> bool:
    real = os.path.normcase(os.path.realpath(path))
    normal = real.replace("\\", "/").lower()
    return real in bundled or any(
        marker in normal
        for marker in (
            ".app/contents/",
            "/openai/chatgpt/bin/",
            "/openai/codex/bin/",
            "/.codex/plugins/.plugin-appserver/",
        )
    )


def _codex_executable(source: str | None = None) -> str:
    if source == "desktop":
        return next((found for path in _bundled_paths() if (found := shutil.which(path))), "codex")
    if source == "standalone":
        return _standalone_executable() or "codex"
    # Desktop bundles stay ahead of PATH and the common install directories.
    return resolve_executable("codex", _bundled_paths())


def _bundled_paths() -> tuple[str, ...]:
    """The CLI a Codex desktop app ships, where the app keeps it instead of on PATH."""
    by_platform = {"darwin": _DESKTOP_CODEX_PATHS, "win32": _WINDOWS_DESKTOP_CODEX_PATHS}
    patterns = by_platform.get(sys.platform, ())
    paths: list[str] = []
    for pattern in patterns:
        expanded = os.path.expanduser(pattern)
        # A content-hash directory has no fixed name; anything else is a literal path.
        paths.extend(sorted(glob.glob(expanded)) if "*" in pattern else [expanded])
    return tuple(paths)


class CodexAdapter(AdapterHooks):
    name = "codex"
    account_env: str | None = "CODEX_HOME"
    persona_filename: str | None = "AGENTS.md"
    account_home = "~/.codex"

    def quota_group(self, model: str) -> str | None:
        # Only the official Codex route shares one quota. A model reached through a third-party
        # route (a "provider/model" slug such as trae-cn/... or google/...) bills elsewhere, so it
        # cools by itself instead of being cooled, or cooling the others, with the official group.
        # `codex/X` is X under a gateway's spelling, so it stays in the official group.
        return "codex" if codex_models.official(model) else None

    def model_spellings(self, model: str) -> tuple[str, ...]:
        return codex_models.spellings(model)

    options_description = (
        "approve_for_me (boolean; Codex's automatic reviewer approves tool calls within the "
        "workspace-write sandbox; not with sandbox or "
        "dangerously_bypass_approvals_and_sandbox), "
        "sandbox (read-only, workspace-write or danger-full-access), "
        "dangerously_bypass_approvals_and_sandbox "
        "(boolean; true skips approvals and disables sandboxing; false or omitted adds no flag), "
        f"{FAST_OPTION}"
    )
    _options = {
        "skip_git_repo_check",
        "model",
        "effort",
        "fast",
        "approve_for_me",
        "dangerously_bypass_approvals_and_sandbox",
        "sandbox",
    }
    _sandboxes = ("read-only", "workspace-write", "danger-full-access")

    def executable_path(self) -> str:
        return _codex_executable(_source())

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        unknown = sorted(set(request.provider_options) - self._options)
        if unknown:
            raise ValueError(f"unsupported codex options: {', '.join(unknown)}")
        # approve_for_me brings its own approvals and sandbox; mixing would depend on order.
        if request.provider_options.get("approve_for_me") is True and (
            "sandbox" in request.provider_options
            or request.provider_options.get("dangerously_bypass_approvals_and_sandbox") is True
        ):
            raise ValueError(
                "codex approve_for_me cannot be combined with sandbox or "
                "dangerously_bypass_approvals_and_sandbox"
            )

        fast_option(request)
        # The app-server's config overrides: what `codex exec` turned these options into, so
        # permissions resolve from the same layers. Model, effort and speed travel with each turn,
        # and bypass with the thread's harness overrides.
        argv: list[str] = []
        for key, value in request.provider_options.items():
            if key in ("skip_git_repo_check", "model", "effort", "fast"):
                continue
            if key == "sandbox":
                if value not in self._sandboxes:
                    raise ValueError("codex sandbox must be one of: " + ", ".join(self._sandboxes))
                argv.extend(("--config", f'sandbox_mode="{value}"'))
            elif not isinstance(value, bool):
                raise ValueError(f"codex option {key} must be a boolean")
            elif value and key == "approve_for_me":
                # The settings `codex exec --approve-for-me` applies (ADR-0032).
                for setting in (
                    'approvals_reviewer="auto_review"',
                    'approval_policy="on-request"',
                    'sandbox_mode="workspace-write"',
                ):
                    argv.extend(("--config", setting))
        return tuple(argv)

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        """Every run goes through a bridge to `codex app-server` (ADR-0120). Fixed permissions
        let its process serve the thread's later turns; any other run, and a run that would not
        be kept, ends the process with its turn."""
        # Options are checked first, so a missing install never hides an invalid request.
        overrides = self.option_args(request)
        mcp_fingerprint = request.mcp_bridge.fingerprint if request.mcp_bridge is not None else None
        if request.mcp_bridge is not None:
            cmd, bridge_args = request.mcp_bridge.bridge_command()
            name = request.mcp_bridge.server_name
            table = (
                f"{{command={json.dumps(cmd, ensure_ascii=False)},"
                f"args={json.dumps(list(bridge_args), ensure_ascii=False)}}}"
            )
            overrides = (*overrides, "--config", f"mcp_servers.{name}={table}")
        source = _source()
        executable = _codex_executable(source)
        if source is not None and executable == "codex":
            name = "desktop" if source == "desktop" else "standalone"
            raise FileNotFoundError(
                f"Selected Codex {name} CLI is unavailable; change the source in AgentNave Settings."
            )
        options = request.provider_options
        mode = _fixed_permissions(options)
        argv = [sys.executable, "-I", str(Path(__file__).with_name("codex_app_server.py"))]
        argv.extend(("--permissions", mode or "config"))
        if mode is None and "sandbox" in options:
            argv.extend(("--sandbox", str(options["sandbox"])))
        turn: dict[str, object] = {
            "session_id": request.session_id,
            "cwd": str(request.cwd),
            "prompt": request.prompt,
        }
        for name in ("model", "effort"):
            turn[name] = None if name not in options else str(options[name])
            if name in options:
                argv.extend(("--turn-option", name))
        if (fast := fast_option(request)) is not None:
            turn["serviceTierForTurn"] = (
                codex_models.FAST_TIER if fast else codex_models.STANDARD_TIER
            )
            argv.extend(("--turn-option", "serviceTierForTurn"))
        if isinstance(model := turn["model"], str):
            # The saved name as the current list spells it; the run reports what Codex ran.
            listed = codex_models.listed_models(model_list_home(request.cwd))
            turn["model"] = listed_spelling(self, model, listed)
        server = ("--", executable, "app-server", *overrides)
        once = PreparedCommand(
            (*argv, "--one-shot", *server),
            request.cwd,
            json.dumps(turn, ensure_ascii=False).encode() + b"\n",
            keep_stdin_open=True,
            capture_line=_capture_line,
            skip_oversized_line=_skip_oversized_line,
        )
        if mode is None:
            return once
        return replace(
            once,
            argv=(*argv, "--keep-alive", *server),
            keep_alive=True,
            launch_inputs=partial(
                _launch_inputs, request.cwd, executable, mcp_fingerprint=mcp_fingerprint
            ),
            session_state=partial(_rollout_state, request.cwd),
            unkept=once,
        )

    def fast_refusal(
        self, model: str, cwd: Path, published: Collection[str], account_dir: str | None
    ) -> str | None:
        # Codex drops a tier its model does not advertise without a word, so it is refused here.
        # Each account keeps a list of its own.
        home = Path(account_dir) if account_dir is not None else model_list_home(cwd)
        fast = codex_models.fast_models(home)
        if fast is None:
            return (
                f"Codex's model list could not be read under {home}, so whether {model} has a "
                "Fast tier is unknown; run Codex once to refresh it, or leave fast out"
            )
        if any(name in fast for name in self.model_spellings(model)):
            return None
        return f"{model} has no Fast tier in Codex's model list; leave fast out or change the model"

    def supports_steer(self, request: InvocationRequest) -> bool:
        return True

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes:
        return encode_steer_frame(message, steer_id=steer_id, turn_seq=turn_seq)

    def steer_ack_event(self, event: dict[str, object]) -> SteerAck | None:
        return parse_steer_ack_event(event)

    def event_model(self, event: dict[str, object]) -> str | None:
        if event.get("type") in ("thread.started", "model.rerouted"):
            return clean_model(event.get("model"))
        return None

    def session_model(
        self, session_id: str | None, *, since: datetime, home: Path | None = None
    ) -> str | None:
        # A turn with no native model in the stream can still have one in its rollout.
        from agentnave.native_sessions import codex_session_model

        return codex_session_model(session_id, since=since, home=home)

    def terminal_event(self, event: dict[str, object]) -> bool:
        return event.get("type") in ("turn.completed", "turn.failed")

    def timeline(
        self, event: dict[str, object], activity: ProviderActivity | None
    ) -> Iterable[Update]:
        kind = event.get("type")
        if kind == "agentnave_timeline_delta":
            if isinstance(text := event.get("delta"), str) and text:
                yield Update(
                    "assistant",
                    str(event.get("item_id") or ""),
                    "append",
                    "running",
                    {"text": text},
                )
            return
        if kind == "turn.completed":
            if usage := object_dict(event.get("usage")):
                yield Update(
                    "usage",
                    data={
                        "scope": "turn",
                        "input_tokens": usage.get("input_tokens"),
                        "output_tokens": usage.get("output_tokens"),
                    },
                )
            return
        if kind not in ("item.started", "item.updated", "item.completed"):
            if kind != "turn.started":
                yield from super().timeline(event, activity)
            return
        item = object_dict(event.get("item"))
        key = str(item.get("id") or "")
        category = item.get("type")
        done = kind == "item.completed"
        op = "finish" if done else "start" if kind == "item.started" else "update"
        status = item.get("status")
        state = "succeeded" if done else "running"
        if status in ("failed", "declined", "error") or item.get("exit_code") not in (None, 0):
            state = "failed"
        elif status in ("cancelled", "interrupted"):
            state = str(status)
        if category == "agent_message" and isinstance(text := item.get("text"), str):
            yield Update("assistant", key, op, state, {"text": text})
        elif category == "reasoning":
            yield Update("thinking", key, op, state)
        elif category == "plan" and isinstance(title := item.get("text"), str):
            yield Update("plan", key, op, state, {"title": title})
        elif category == "error":
            yield Update("error", state="failed", data={"code": "provider_failed"})
        elif activity and activity.kind == "tool":
            family = {
                "command_execution": "command",
                "mcp_tool_call": "mcp",
                "web_search": "search",
                "file_change": "file",
            }.get(str(category), "tool")
            name = "shell" if family == "command" else activity.tool_name
            yield Update(
                "tool",
                key,
                op,
                state,
                {
                    "category": family,
                    "name": name,
                    "exit_code": item.get("exit_code"),
                    "duration_ms": item.get("duration_ms"),
                },
            )
            if family == "file" and done and isinstance(changes := item.get("changes"), list):
                for change in cast(list[object], changes):
                    entry = object_dict(change)
                    yield Update(
                        "file",
                        state=state,
                        data={"action": entry.get("action"), "path": entry.get("path")},
                    )

    def activity(self, event: dict[str, object]) -> ProviderActivity | None:
        event_type = event.get("type")
        if event_type in ("thread.started", "turn.started", "turn.completed", "turn.failed"):
            return ProviderActivity(
                "lifecycle",
                str(event_type),
                "reasoning" if event_type == "turn.started" else str(event_type),
                message=(
                    brief(object_dict(event.get("error")).get("message"))
                    if event_type == "turn.failed"
                    else None
                ),
                blocking_error="provider_failed" if event_type == "turn.failed" else None,
            )
        if event_type == "error":
            # Retries may still recover (for example via the HTTPS fallback), so never a blocker.
            return ProviderActivity("retry", "error", "retrying")
        if event_type not in ("item.started", "item.updated", "item.completed"):
            return None
        item = object_dict(event.get("item"))
        item_type = item.get("type")
        if item_type == "agent_message":
            return ProviderActivity(
                "message",
                str(event_type),
                message=brief(item.get("text")),
                public_output=brief(item.get("text"), 1000),
            )
        if item_type in ("command_execution", "mcp_tool_call", "web_search", "file_change"):
            return ProviderActivity(
                "tool",
                str(event_type),
                brief(item.get("status")),
                brief(item.get("tool")) or str(item_type),
                tool_call_id=brief(item.get("id")),
            )
        if item_type == "reasoning":
            return ProviderActivity("lifecycle", str(event_type), "reasoning")
        return None

    def is_progress(self, event: dict[str, object], activity: ProviderActivity | None) -> bool:
        # Reconnect notices arrive as `error` events (a retry activity) or as non-fatal `error`
        # items; neither means the turn moved.
        item = object_dict(event.get("item"))
        if event.get("type") in ("item.started", "item.updated", "item.completed") and (
            item.get("type") == "error"
        ):
            return False
        return super().is_progress(event, activity)

    def quota_reset(self, stdout: bytes, stderr: bytes, now: datetime) -> datetime | None:
        events = parse_json_lines(stdout.decode(errors="replace"))
        errors = [event for event in events if event.get("type") in ("turn.failed", "error")]
        for event in reversed(errors):
            if reset := parse_reset(json.dumps(event, ensure_ascii=False), now):
                return reset
        return parse_reset(stderr.decode(errors="replace"), now)

    def usage_query(self, model: str | None) -> UsageQuery | None:
        if model and not codex_models.official(model):
            return None  # a third-party route is not billed by the official Codex account
        return UsageQuery(
            (self.executable_path(), "app-server"),
            codex_output_reset,
            stdin=CODEX_REQUESTS,
            complete=codex_answered,
        )

    def event_session_id(self, event: dict[str, object]) -> str | None:
        return session_field(event, "thread_id") if event.get("type") == "thread.started" else None

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        events = parse_json_lines(stdout.decode(errors="replace").strip())
        session_id = next(
            (
                value
                for event in reversed(events)
                if event.get("type") == "thread.started"
                and isinstance(value := event.get("thread_id"), str)
            ),
            None,
        )
        output: str | None = None
        for event in reversed(events):
            if event.get("type") != "item.completed":
                continue
            item = object_dict(event.get("item"))
            if item.get("type") != "agent_message" or not isinstance(text := item.get("text"), str):
                continue
            if item.get("phase") == "final_answer":
                output = text
                break
            if output is None:
                output = text
        output = output or ""
        terminal = next(
            (
                event
                for event in reversed(events)
                if event.get("type") in ("turn.completed", "turn.failed")
            ),
            None,
        )
        raw_usage = object_dict(terminal.get("usage")) if terminal is not None else {}
        usage: TokenUsage | None = (
            token_usage(
                input_tokens=raw_usage.get("input_tokens"),
                output_tokens=raw_usage.get("output_tokens"),
                cached_input_tokens=raw_usage.get("cached_input_tokens"),
                reasoning_output_tokens=raw_usage.get("reasoning_output_tokens"),
                total_tokens=raw_usage.get("total_tokens"),
            )
            if raw_usage
            else None
        )

        if returncode == 0 and terminal is not None and terminal.get("type") == "turn.completed":
            if not output.strip():
                return ParsedProviderResult(
                    InvocationStatus.FAILED,
                    output,
                    session_id,
                    error_message="codex turn completed without a reply",
                    usage=usage,
                )
            return ParsedProviderResult(InvocationStatus.SUCCEEDED, output, session_id, usage=usage)

        error_event = next(
            (event for event in reversed(events) if event.get("type") in ("turn.failed", "error")),
            None,
        )
        raw_error = ""
        if error_event is not None:
            error = error_event.get("error")
            error_mapping = object_dict(error)
            if error_mapping:
                raw_error = str(error_mapping.get("message", error_mapping))
            else:
                raw_error = str(error_event.get("message", error or ""))
        raw_error = raw_error or stderr.decode(errors="replace")
        fallback = (
            "codex stream ended without a completion event"
            if terminal is None
            else f"codex exited with status {returncode}"
        )
        message = error_summary(raw_error, fallback)
        # A turn that failed on a rejected credential needs the user to sign in again.
        status = (
            InvocationStatus.BLOCKED
            if "401 unauthorized" in message.lower()
            else failure_status(message)
        )
        return ParsedProviderResult(status, output, session_id, error_message=message, usage=usage)
