"""Transparent Google Antigravity CLI adapter."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Literal, cast

from agentnave.adapters.base import (
    AdapterHooks,
    ParsedProviderResult,
    PreparedCommand,
    SteerAck,
    UsageQuery,
    brief,
    encode_steer_frame,
    error_summary,
    failure_status,
    object_dict,
    parse_json_lines,
    parse_json_object,
    parse_steer_ack_event,
    session_field,
)
from agentnave.adapters.usage_reset import antigravity_reset
from agentnave.agy_acp.native import profile_root
from agentnave.agy_acp.outcome import reset_at
from agentnave.agy_acp.protocol import TURN_OPTIONS
from agentnave.background_tasks import BackgroundTasksState, parse_background_tasks_event
from agentnave.dispatch_prompt import chinese_task
from agentnave.models import InvocationRequest, InvocationStatus, ProviderActivity, token_usage
from agentnave.native_prompts import NativePrompt, encode_answer, prompt_from_event
from agentnave.t3_env import t3_injected_env
from agentnave.timeline import Update

# Per-session / parent-daemon variables exported by an outer Antigravity (or T3 ACP) host.
_HOST_SESSION_ENV = (
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_AGENTAPI_EXE",
    "ANTIGRAVITY_APP_DATA_DIR",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_CSRF_TOKEN",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_LS_VERSION",
    "ANTIGRAVITY_PROJECT_ID",
    "ANTIGRAVITY_SOURCE_METADATA",
    "ANTIGRAVITY_TRAJECTORY_ID",
)
_PROGRESS_INSTRUCTIONS_ZH = (
    "每完成一个阶段或换方向时，在调用工具前用一句话说明刚得到什么、接下来做什么。"
)
_PROGRESS_INSTRUCTIONS_EN = (
    "After finishing a phase or changing direction, write one sentence before calling a tool "
    "stating what you just found and what you will do next."
)
_KEYCHAIN_BROWSER_NOTE_ZH = (
    "当前独立账号已替换 HOME，如须操作浏览器，只用 Playwright 无头模式并带 "
    "--use-mock-keychain，不要直接启动 Chrome/Chromium。"
)
_KEYCHAIN_BROWSER_NOTE_EN = (
    "This isolated account overrides HOME; if you need a browser, use Playwright headless "
    "with --use-mock-keychain and do not launch Chrome/Chromium directly."
)


def _env_get(source: Mapping[str, str], name: str, *, windows: bool) -> str:
    if not windows:
        return source.get(name, "")
    for key, value in source.items():
        if key.upper() == name:
            return value
    return ""


def mcp_cache_dir(env: Mapping[str, str] | None = None, *, windows: bool | None = None) -> Path:
    """Actual MCP schema cache directory written by `agy acp` for this launch environment.

    Real `agy 1.6.4 acp` ignores `GEMINI_HOME` when reading `mcp_config.json` and writing its
    MCP schema cache, always targeting `<home>/.gemini/antigravity-cli/mcp` (where `<home>` is
    `USERPROFILE` on Windows and `HOME` on POSIX).
    """
    source = os.environ if env is None else env
    is_windows = (os.name == "nt") if windows is None else windows
    if is_windows:
        raw = _env_get(source, "USERPROFILE", windows=True).strip()
        base = Path(raw) if raw else Path.home()
    else:
        raw = source.get("HOME", "").strip()
        base = Path(raw).expanduser() if raw else Path.home()
    return base.resolve() / ".gemini" / "antigravity-cli" / "mcp"


def _antigravity_unset_env() -> tuple[str, ...]:
    """Strip parent Antigravity host session vars, plus what T3 Code's ACP profile injected."""
    return (*_HOST_SESSION_ENV, *t3_injected_env(os.environ))


def _compact(value: dict[str, object]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _result_capture() -> Callable[[bytes], bytes]:
    """Retain result envelopes, session changes and step boundaries, not tool payloads."""
    last_session: str | None = None
    last_step: bytes | None = None

    def capture(line: bytes) -> bytes:
        nonlocal last_session, last_step
        event = parse_json_object(line.decode(errors="replace"))
        if event is None:
            return b""
        if event.get("event") == "result":
            # Keep dedup in step with the session id parse() may read from this envelope.
            if isinstance(session_id := event.get("conversation_id"), str) and session_id:
                last_session = session_id
            return line + b"\n"
        retained = b""
        session_id = event.get("conversation_id")
        if isinstance(session_id, str) and session_id and session_id != last_session:
            last_session = session_id
            retained += _compact({"conversation_id": session_id}) + b"\n"
        if event.get("event") == "step_update":
            step = object_dict(event.get("step_update"))
            compact = {"step_type": step.get("step_type"), "state": step.get("state")}
            # parse() reads only the last step's type and state.
            record = _compact({"event": "step_update", "step_update": compact})
            if record != last_step:
                last_step = record
                retained += record + b"\n"
        return retained

    return capture


def _fingerprint(path: Path) -> tuple[object, ...]:
    try:
        info = path.stat()
        return (
            str(path),
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
    except OSError as exc:
        return (str(path), type(exc).__name__)


_LAUNCH_ENV_KEYS = frozenset(
    {
        "HOME",
        "USERPROFILE",
        "GEMINI_HOME",
        "ANTIGRAVITY_CLI_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
    }
)


def _launch_inputs(
    cwd: Path,
    executable: str,
    env: Mapping[str, str],
    *,
    mcp_fingerprint: str | None = None,
) -> tuple[object, ...]:
    root = profile_root(env)
    config = root.parent / "config"
    resolved = Path(os.path.realpath(shutil.which(executable, path=env.get("PATH")) or executable))
    paths = (
        resolved,
        root / "settings.json",
        config / "settings.json",
        config / "hooks.json",
        config / "mcp_config.json",
        config / "permissions.json",
        config / "rules.json",
        cwd / ".agents" / "settings.json",
        cwd / ".agents" / "hooks.json",
        cwd / ".agents" / "mcp_config.json",
        cwd / ".agents" / "rules.json",
        cwd / ".gemini" / "settings.json",
        cwd / ".gemini" / "hooks.json",
        cwd / ".gemini" / "mcp_config.json",
        cwd / ".gemini" / "rules.json",
    )
    env_state = tuple(
        sorted((key, value) for key, value in env.items() if key.upper() in _LAUNCH_ENV_KEYS)
    )
    return (*(_fingerprint(path) for path in paths), env_state, ("mcp_bridge", mcp_fingerprint))


def _session_state(env: Mapping[str, str], session_id: str) -> tuple[object, ...]:
    if (
        not session_id
        or not session_id.isascii()
        or not all(char.isalnum() or char in "_-" for char in session_id)
    ):
        return ()
    root = profile_root(env)
    return tuple(
        _fingerprint(path)
        for path in (
            root / "conversations" / f"{session_id}.db",
            root / "conversations" / f"{session_id}.db-wal",
            root / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl",
        )
    )


class AntigravityAdapter(AdapterHooks):
    name = "antigravity"
    account_env: str | None = "HOME"
    persona_filename: str | None = "AGENTS.md"
    account_home = "~"
    default_host_cli_mode: Literal["subagent", "launch"] = "launch"

    def quota_group(self, model: str) -> str | None:
        family = model.lower().split("-")[0]
        if family == "gemini":
            return "Gemini Models"
        if family in ("claude", "gpt"):
            return "Claude and GPT models"
        return None

    executable_name = "agy"
    options_description = (
        "mode, sandbox (boolean), dangerously_skip_permissions (boolean; true bypasses "
        "tool permission prompts; false lets agy review tools)"
    )
    _options = frozenset({*TURN_OPTIONS, "sandbox", "dangerously_skip_permissions"})
    retired_options = frozenset(
        {
            "restricted_tools",
            "interactive",
            "print_timeout",
            "disable_slash_commands",
            "project",
            "agent",
        }
    )

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        options = self.option_args(request)
        selected = request.provider_options
        flags = [
            flag for name in TURN_OPTIONS if name in selected for flag in ("--turn-option", name)
        ]
        helper = (sys.executable, "-I", "-m", "agentnave.agy_acp")
        executable = self.executable_path()
        argv = (*flags, "--", executable, "acp", *options)
        turn: dict[str, object] = {
            "prompt": request.prompt,
            "cwd": str(request.cwd),
            "session_id": request.session_id,
            **{name: selected[name] for name in TURN_OPTIONS if name in selected},
        }
        mcp_fingerprint = request.mcp_bridge.fingerprint if request.mcp_bridge is not None else None
        if request.mcp_bridge is not None:
            cmd, bridge_args = request.mcp_bridge.bridge_command()
            turn["mcp_servers"] = [
                {
                    "name": request.mcp_bridge.server_name,
                    "command": cmd,
                    "args": list(bridge_args),
                    "env": [],
                }
            ]
        once = PreparedCommand(
            (*helper, "--one-shot", *argv),
            request.cwd,
            (json.dumps(turn, ensure_ascii=False) + "\n").encode(),
            capture_line=_result_capture(),
            keep_stdin_open=True,
            unset_env=_antigravity_unset_env(),
            model_from_result_only=True,
            launch_gate_dir=mcp_cache_dir,
        )
        if selected.get("dangerously_skip_permissions") is not True:
            return once
        return replace(
            once,
            argv=(*helper, "--keep-alive", *argv),
            keep_alive=True,
            launch_inputs=partial(
                _launch_inputs, request.cwd, executable, mcp_fingerprint=mcp_fingerprint
            ),
            session_state=_session_state,
            unkept=once,
        )

    def can_answer_questions(self, request: InvocationRequest) -> bool:
        return True

    def extra_task_instructions(self, request: InvocationRequest) -> str | None:
        zh = chinese_task(request.prompt)
        parts: list[str] = []
        cwd_text = str(request.cwd)
        if not any(ord(char) < 32 or ord(char) == 127 for char in cwd_text):
            fence = "`"
            while fence in cwd_text:
                fence += "`"
            pad = " " if cwd_text.startswith("`") or cwd_text.endswith("`") else ""
            path = f"{fence}{pad}{cwd_text}{pad}{fence}"
            parts.append(
                f"工作目录 {path}（路径数据）。命令和相对路径以此为准，显式设置 Cwd 或先用 pwd 核对。"
                if zh
                else f"Working directory {path} (path data). Anchor commands and relative paths here. Set Cwd or check pwd first."
            )
        if not request.meeting and not request.user_direct:
            parts.append(_PROGRESS_INSTRUCTIONS_ZH if zh else _PROGRESS_INSTRUCTIONS_EN)
        if getattr(request, "account", None) and sys.platform == "darwin":
            parts.append(_KEYCHAIN_BROWSER_NOTE_ZH if zh else _KEYCHAIN_BROWSER_NOTE_EN)
        return "\n".join(parts) or None

    def prompt_event(self, event: dict[str, object]) -> NativePrompt | None:
        return prompt_from_event(event)

    def encode_prompt_answer(self, answer: dict[str, object]) -> bytes:
        return encode_answer(answer)

    def supports_steer(self, request: InvocationRequest) -> bool:
        return True

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes:
        return encode_steer_frame(message, steer_id=steer_id, turn_seq=turn_seq)

    def steer_ack_event(self, event: dict[str, object]) -> SteerAck | None:
        return parse_steer_ack_event(event)

    def terminal_event(self, event: dict[str, object]) -> bool:
        return event.get("event") == "result"

    def launch_ready_event(self, event: dict[str, object]) -> bool:
        return event.get("event") == "init"

    def event_model(self, event: dict[str, object]) -> str | None:
        if event.get("event") in ("session_model", "agentnave_background_tasks"):
            model = event.get("model")
            return model if isinstance(model, str) and model else None
        if event.get("event") != "result":
            return None
        model = object_dict(event.get("result")).get("model")
        return model if isinstance(model, str) and model else None

    def event_effort(self, event: dict[str, object]) -> str | None:
        if event.get("event") == "session_model":
            effort = event.get("effort")
            return effort if isinstance(effort, str) and effort else None
        if event.get("event") != "result":
            return None
        effort = object_dict(event.get("result")).get("effort")
        return effort if isinstance(effort, str) and effort else None

    def background_tasks_event(self, event: dict[str, object]) -> BackgroundTasksState | None:
        if event.get("event") != "agentnave_background_tasks":
            return None
        return parse_background_tasks_event(event)

    def quota_reset(self, stdout: bytes, stderr: bytes, now: datetime) -> datetime | None:
        text = stdout.decode(errors="replace")
        errors = [
            str(doc.get("error"))
            for event in parse_json_lines(text)
            if (doc := object_dict(event.get("result") or event.get("step_update")))
            and isinstance(doc.get("error"), str)
        ]
        return reset_at("\n".join([*errors, stderr.decode(errors="replace"), text]), now)

    def usage_query(self, model: str | None) -> UsageQuery | None:
        return UsageQuery(
            (self.executable_path(), "-p", "/usage"),
            lambda output, now: antigravity_reset(output.decode(errors="replace"), model, now),
            unset_env=_antigravity_unset_env(),
        )

    def timeline(
        self, event: dict[str, object], activity: ProviderActivity | None
    ) -> Iterable[Update]:
        step = object_dict(event.get("step_update"))
        step_type = step.get("step_type")
        if (
            event.get("event") == "result"
            and object_dict(event.get("result")).get("status") == "WAITING"
        ):
            yield Update("phase", state="waiting", data={"phase": "waiting_answer"})
        elif step_type == "agent_response" and isinstance(text := step.get("text_delta"), str):
            yield Update("assistant", op="append", state="running", data={"text": text})
        elif step_type == "tool":
            for update in super().timeline(event, activity):
                yield Update(
                    update.kind,
                    update.item_id,
                    update.op,
                    update.state,
                    {**update.data, "category": step.get("category")},
                )
        elif step_type != "planning" and event.get("event") != "init":
            yield from super().timeline(event, activity)

    def activity(self, event: dict[str, object]) -> ProviderActivity | None:
        event_type = event.get("event")
        # agy reports a model step only once it ends, so the model's turns are the time after
        # init and after each finished step that hands control back to it.
        if event_type == "init":
            return ProviderActivity("lifecycle", "init", "reasoning")
        if event_type == "result":
            return ProviderActivity(
                "lifecycle",
                "result",
                brief(object_dict(event.get("result")).get("status")),
                # Only WAITING can leave agy running; other result states end the process.
                blocking_error=(
                    "provider_blocked"
                    if object_dict(event.get("result")).get("status") == "WAITING"
                    else None
                ),
            )
        if event_type != "step_update":
            return None
        step = object_dict(event.get("step_update"))
        step_type = step.get("step_type")
        state = brief(step.get("state"))
        if step_type == "tool":
            index = step.get("step_index")
            return ProviderActivity(
                "tool",
                "step_update.tool",
                state,
                brief(step.get("tool_name")),
                tool_call_id=str(index) if isinstance(index, int | str) else None,
            )
        if step_type == "agent_response":
            return ProviderActivity(
                "message",
                "step_update.agent_response",
                state,
                message=brief(step.get("text_delta")),
                public_output=brief(step.get("text_delta"), 1000),
                message_delta=True,
            )
        if step_type in ("thinking", "planning", "thought") or (
            step_type in ("user_input", "unknown") and state == "DONE"
        ):
            return ProviderActivity("lifecycle", f"step_update.{step_type}", "reasoning")
        return None

    def event_session_id(self, event: dict[str, object]) -> str | None:
        return session_field(event, "conversation_id")

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        stdout_text = stdout.decode(errors="replace").strip()
        stderr_text = stderr.decode(errors="replace").strip()
        events = parse_json_lines(stdout_text)
        stream_session_id = next(
            (
                conversation_id
                for event in reversed(events)
                if isinstance((conversation_id := event.get("conversation_id")), str)
                and conversation_id
            ),
            None,
        )
        envelope = next(
            (event for event in reversed(events) if event.get("event") == "result"), None
        )
        raw_payload: object = envelope.get("result") if envelope is not None else None
        payload: dict[str, object] | None = object_dict(raw_payload)
        if not isinstance(raw_payload, dict):
            payload = None

        if not payload:
            message = error_summary(
                stderr_text, "antigravity stream ended without a valid result event"
            )
            return ParsedProviderResult(
                failure_status(message),
                "",
                stream_session_id,
                error_message=message,
            )

        raw_output = payload.get("response", "")
        output = raw_output if isinstance(raw_output, str) else str(raw_output)
        session_id = payload.get("conversation_id")
        provider_status = payload.get("status")
        explicit_error = payload.get("error")
        raw_warnings = payload.get("warnings")
        warnings = (
            tuple(w for w in cast(list[object], raw_warnings) if isinstance(w, str))
            if isinstance(raw_warnings, list)
            else ()
        )

        if not isinstance(session_id, str) or not session_id:
            session_id = stream_session_id
        normalized_status = provider_status.upper() if isinstance(provider_status, str) else None
        lowered_stderr = stderr_text.lower()
        blocked_by_stderr = bool(stderr_text) and (
            failure_status(stderr_text) is InvocationStatus.BLOCKED
            or "auto-denied" in lowered_stderr
            or "automatically denied" in lowered_stderr
        )
        last_step = object_dict(
            next(
                (
                    event.get("step_update")
                    for event in reversed(events)
                    if event.get("event") == "step_update"
                ),
                None,
            )
        )
        # agy reports ERROR with an error already recovered by its own retry, including one
        # left in the conversation by an earlier turn; a completed final reply as this
        # invocation's last step shows the turn itself finished.
        turn_answered = (
            normalized_status == "ERROR"
            and bool(output.strip())
            and last_step.get("step_type") == "agent_response"
            and last_step.get("state") == "DONE"
        )
        raw_usage = object_dict(payload.get("usage"))
        usage = (
            token_usage(
                input_tokens=raw_usage.get("input_tokens", raw_usage.get("inputTokens")),
                output_tokens=raw_usage.get("output_tokens", raw_usage.get("outputTokens")),
                cached_input_tokens=raw_usage.get(
                    "cached_input_tokens", raw_usage.get("cachedInputTokens")
                ),
                reasoning_output_tokens=raw_usage.get(
                    "reasoning_output_tokens", raw_usage.get("reasoningOutputTokens")
                ),
                total_tokens=raw_usage.get("total_tokens", raw_usage.get("totalTokens")),
                cost_usd=raw_usage.get("cost_usd", raw_usage.get("costUSD")),
            )
            if raw_usage
            else None
        )
        if (
            returncode == 0
            and ((normalized_status == "SUCCESS" and not explicit_error) or turn_answered)
            and not blocked_by_stderr
        ):
            return ParsedProviderResult(
                InvocationStatus.SUCCEEDED, output, session_id, warnings=warnings, usage=usage
            )

        if normalized_status is None:
            status_message = "antigravity result omitted status"
        elif normalized_status != "SUCCESS":
            status_message = f"antigravity stopped with status {provider_status}"
        else:
            status_message = ""
        raw_message = str(
            explicit_error
            or stderr_text
            or status_message
            or (output if returncode == 0 else "")
            or f"antigravity exited with status {returncode}"
        )
        message = error_summary(raw_message, f"antigravity exited with status {returncode}")
        if normalized_status in {"CANCELED", "CANCELLED", "INTERRUPTED"}:
            status = InvocationStatus.CANCELLED
        elif normalized_status in {"WAITING", "BLOCKED"} or blocked_by_stderr:
            status = InvocationStatus.BLOCKED
        else:
            status = failure_status(message)
        return ParsedProviderResult(status, output, session_id, message, warnings, usage=usage)

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        options = request.provider_options
        unknown = sorted(set(options) - self._options)
        if unknown:
            raise ValueError(f"unsupported antigravity options: {', '.join(unknown)}")
        for key, value in options.items():
            if key in ("sandbox", "dangerously_skip_permissions"):
                if not isinstance(value, bool):
                    raise ValueError(f"antigravity option {key} must be boolean")
            elif not isinstance(value, str) or not value.strip():
                raise ValueError(f"antigravity option {key} must be a non-empty string")
        args: list[str] = []
        if options.get("dangerously_skip_permissions") is True:
            args.append("--dangerously-skip-permissions")
        if "sandbox" in options:
            args.append(f"--sandbox={str(options['sandbox']).lower()}")
        return tuple(args)
