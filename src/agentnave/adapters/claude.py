"""Transparent Claude Code CLI adapter."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import uuid4

from agentnave.adapters.base import (
    FAST_OPTION,
    AdapterHooks,
    ParsedProviderResult,
    PreparedCommand,
    SteerAck,
    UsageQuery,
    brief,
    encode_steer_frame,
    error_summary,
    failure_status,
    fast_option,
    object_dict,
    option_args,
    parse_json_lines,
    parse_json_object,
    parse_steer_ack_event,
    resolve_executable,
    session_field,
)
from agentnave.adapters.quota_reset import parse_reset
from agentnave.adapters.usage_reset import claude_reset
from agentnave.background_tasks import BackgroundTasksState, parse_background_tasks_event
from agentnave.models import (
    BotMcpBridgeSpec,
    InvocationRequest,
    InvocationStatus,
    ProviderActivity,
    token_usage,
)
from agentnave.native_prompts import NativePrompt, encode_answer, prompt_from_event
from agentnave.native_sessions import assistant_model
from agentnave.temp_dir import usable_temp_dir
from agentnave.timeline import Update

# The models Claude Code runs in fast mode on the Anthropic API (settings reference, `fastMode`).
# Opus 5.6 is not one: it shows fast mode on and runs at standard speed. An alias counts once the
# App has read from Claude Code's model picker that its model takes fast mode (ADR-0171).
_FAST_MODELS = frozenset({"claude-fable-5-2", "claude-opus-5-5", "claude-opus-5"})

# CodeBuddy leaves permission_denials empty and reports a denial only in the tool result.
_DENIED = re.compile(r"Error: Permission to use (\S{1,64}) has been denied")


def _denied_tools(event: dict[str, object]) -> list[str]:
    if event.get("type") != "user" or event.get("parent_tool_use_id") is not None:
        return []
    content = object_dict(event.get("message")).get("content")
    names: list[str] = []
    for raw in cast(list[object], content) if isinstance(content, list) else []:
        block = object_dict(raw)
        if block.get("type") != "tool_result":
            continue
        parts = block.get("content")
        texts = (
            [object_dict(part).get("text") for part in cast(list[object], parts)]
            if isinstance(parts, list)
            else [parts]
        )
        for text in texts:
            if isinstance(text, str) and (match := _DENIED.match(text)):
                names.append(match.group(1))
    return names


_MODES = frozenset({"auto", "bypassPermissions"})

# A Claude Code session exports these to what it launches; a claude started with them acts as part
# of that session (its id, messaging socket and token, effort, the app it records as its
# entrypoint, the host's account and login refresh). Dispatched Claude never keeps them, on every
# path: the interactive run and the usage query (ADR-0056, ADR-0108).
HOST_SESSION_ENV = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
    "CLAUDE_CODE_ACCOUNT_UUID",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_HOST_SESSION_ID",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_DESKTOP_APP_VERSION",
    "CLAUDE_EFFORT",
    "CLAUDE_PID",
    "CLAUDE_AGENT_SDK_VERSION",
)
# Variables that may make Claude Code bill or log in some other way than the account's stored
# login; they stay (ADR-0058) and the receipt says so.
_LOGIN_OVERRIDES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
_DEFAULT_BASE_URL = "https://api.anthropic.com"


def _result_capture() -> Callable[[bytes], bytes]:
    last_session: str | None = None

    def capture(line: bytes) -> bytes:
        nonlocal last_session
        event = parse_json_object(line.decode(errors="replace"))
        if event is None:
            return b""
        if event.get("type") == "result":
            return line + b"\n"
        denied = b"".join(
            json.dumps({"permission_denial": {"tool_name": name}}).encode() + b"\n"
            for name in _denied_tools(event)
        )
        if denied:
            return denied
        # Keep only session changes for parse's fallback, not deltas or tool payloads.
        session_id = event.get("session_id")
        if not isinstance(session_id, str) or session_id == last_session:
            return b""
        last_session = session_id
        return json.dumps({"session_id": session_id}).encode() + b"\n"

    return capture


def _write_mcp_config_file(spec: BotMcpBridgeSpec) -> Path:
    cmd, bridge_args = spec.bridge_command()
    payload = {
        "mcpServers": {
            spec.server_name: {
                "command": cmd,
                "args": list(bridge_args),
            }
        }
    }
    fd, raw_path = tempfile.mkstemp(prefix="agentnave-mcp-", suffix=".json", dir=usable_temp_dir())
    path = Path(raw_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


def print_command(adapter: ClaudeAdapter, request: InvocationRequest) -> PreparedCommand:
    """One `--print` stream-json run, the contract CodeBuddy keeps; Claude itself only runs
    interactively (ADR-0056)."""
    argv = [
        adapter.executable_path(),
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
    ]
    if request.session_id is not None:
        argv.append(f"--resume={request.session_id}")
    argv.extend(adapter.option_args(request))
    cleanup: tuple[Path, ...] = ()
    if request.mcp_bridge is not None:
        mcp_path = _write_mcp_config_file(request.mcp_bridge)
        argv.extend(("--mcp-config", str(mcp_path)))
        cleanup = (mcp_path,)
    return PreparedCommand(
        tuple(argv),
        request.cwd,
        request.prompt.encode(),
        cleanup_paths=cleanup,
        capture_line=_result_capture(),
        unset_env=adapter.host_session_env,
    )


class ClaudeAdapter(AdapterHooks):
    name = "claude"
    options_description = f"permission_mode, permission_fallback (auto or bypassPermissions; set by the permission tier), agent, fallback_model, max_budget_usd, {FAST_OPTION}"
    executable = "claude"
    account_env: str | None = "CLAUDE_CONFIG_DIR"
    persona_filename: str | None = "CLAUDE.md"
    account_home = "~/.claude"
    host_session_env: tuple[str, ...] = HOST_SESSION_ENV
    # Dispatch only runs interactively now (ADR-0056); a seat saved with the old switch drops it.
    retired_options = frozenset({"restricted_tools", "interactive"})
    _options = {
        "model": "--model",
        "effort": "--effort",
        "permission_mode": "--permission-mode",
        "agent": "--agent",
        "fallback_model": "--fallback-model",
        "max_budget_usd": "--max-budget-usd",
    }

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        options = dict(request.provider_options)
        fast_option(request)
        options.pop("fast", None)
        fallback = options.pop("permission_fallback", None)
        if fallback is not None and (
            fallback not in _MODES or options.get("permission_mode") not in _MODES - {fallback}
        ):
            raise ValueError(
                "permission_fallback must be auto or bypassPermissions, "
                "with permission_mode set to the other one"
            )
        return option_args(replace(request, provider_options=options), self._options)

    def executable_path(self) -> str:
        return resolve_executable(self.executable)

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        options = self.option_args(request)
        fallback = request.provider_options.get("permission_fallback")
        cleanup: tuple[Path, ...] = ()
        if request.mcp_bridge is not None:
            mcp_path = _write_mcp_config_file(request.mcp_bridge)
            options = (*options, "--mcp-config", str(mcp_path))
            cleanup = (mcp_path,)
        argv = [
            sys.executable,
            "-I",
            "-m",
            "agentnave.claude_tui",
            "run",
            "--claude",
            self.executable_path(),
        ]
        if request.session_id is not None:
            argv.extend(("--resume", request.session_id))
        if isinstance(fallback, str):
            argv.extend(("--fallback", fallback))
        if (fast := fast_option(request)) is not None:
            argv.extend(("--fast", "on" if fast else "off"))
        argv.extend(("--", *options))
        return PreparedCommand(
            tuple(argv),
            request.cwd,
            (json.dumps({"prompt": request.prompt}, ensure_ascii=False) + "\n").encode(),
            cleanup_paths=cleanup,
            capture_line=_result_capture(),
            keep_stdin_open=True,
            unset_env=self.host_session_env,
            temp_dir_env="AGENTNAVE_CLAUDE_TMP" if os.name == "nt" else None,
        )

    def fast_refusal(
        self, model: str, cwd: Path, published: Collection[str], account_dir: str | None
    ) -> str | None:
        if model in published or model.removesuffix("[1m]") in {*_FAST_MODELS, *published}:
            return None
        return (
            f"{model} has no fast mode in Claude Code; models with it: "
            f"{', '.join(sorted(_FAST_MODELS))}"
        )

    def can_answer_questions(self, request: InvocationRequest) -> bool:
        return True

    def terminal_event(self, event: dict[str, object]) -> bool:
        return event.get("type") == "result"

    def prompt_event(self, event: dict[str, object]) -> NativePrompt | None:
        return prompt_from_event(event)

    def background_tasks_event(self, event: dict[str, object]) -> BackgroundTasksState | None:
        if event.get("type") != "agentnave_background_tasks":
            return None
        return parse_background_tasks_event(event)

    def encode_prompt_answer(self, answer: dict[str, object]) -> bytes:
        return encode_answer(answer)

    def supports_steer(self, request: InvocationRequest) -> bool:
        return True

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes:
        return encode_steer_frame(message, steer_id=steer_id, turn_seq=turn_seq)

    def steer_ack_event(self, event: dict[str, object]) -> SteerAck | None:
        return parse_steer_ack_event(event)

    def event_model(self, event: dict[str, object]) -> str | None:
        return assistant_model(event, include_init=self.name == "claude")

    def is_progress(self, event: dict[str, object], activity: ProviderActivity | None) -> bool:
        # Heartbeats and rate-limit notices arrive whether or not the model is working.
        kind = event.get("type")
        if kind in ("keep_alive", "rate_limit_event"):
            return False
        if kind == "stream_event" and object_dict(event.get("event")).get("type") == "ping":
            return False
        return super().is_progress(event, activity)

    def timeline(
        self, event: dict[str, object], activity: ProviderActivity | None
    ) -> Iterable[Update]:
        kind = event.get("type")
        message = object_dict(event.get("message"))
        content = message.get("content")
        if (
            self.name != "claude"
            or kind not in ("assistant", "user")
            or not isinstance(content, list)
        ):
            # The shared activity feed carries only a 1000-character preview. Reuse its
            # selection, but never let that tail replace an already streamed message.
            if activity and activity.kind == "message" and activity.public_output:
                nested = object_dict(event.get("event"))
                blocks = (
                    cast(list[object], content)
                    if isinstance(content, list)
                    else [nested.get("content_block"), nested.get("delta")]
                )
                for raw in reversed(blocks):
                    block = object_dict(raw)
                    text = block.get("text")
                    if (
                        block.get("type") in ("text", "text_delta")
                        and isinstance(text, str)
                        and text.endswith(activity.public_output)
                    ):
                        if len(text) > len(activity.public_output):
                            activity = replace(activity, public_output=text)
                        break
            yield from super().timeline(event, activity)
            return
        # One API message can span multiple transcript rows, each starting at block zero.
        row_id = uuid4().hex
        for index, raw in enumerate(cast(list[object], content)):
            block = object_dict(raw)
            block_type = block.get("type")
            key = f"{row_id}:{index}"
            if (
                kind == "assistant"
                and block_type == "text"
                and isinstance(text := block.get("text"), str)
            ):
                yield Update("assistant", key, "finish", "succeeded", {"text": text})
            elif kind == "assistant" and block_type in ("thinking", "redacted_thinking"):
                yield Update("thinking", key, "start", "running")
            elif kind == "assistant" and block_type == "tool_use":
                yield Update(
                    "tool",
                    str(block.get("id") or ""),
                    "start",
                    "running",
                    {"name": block.get("name")},
                )
            elif kind == "user" and block_type == "tool_result":
                state = "failed" if block.get("is_error") is True else "succeeded"
                yield Update("tool", str(block.get("tool_use_id") or ""), "finish", state)
        if kind == "assistant" and (event.get("error") or message.get("stop_reason") == "error"):
            yield Update("error", state="failed", data={"code": "provider_failed"})

    def activity(self, event: dict[str, object]) -> ProviderActivity | None:
        event_type = event.get("type")
        if event_type == "system":
            return self._system_activity(event)
        if event_type == "stream_event":
            nested = object_dict(event.get("event"))
            block = object_dict(nested.get("content_block"))
            delta = object_dict(nested.get("delta"))
            if nested.get("type") == "message_start":
                return ProviderActivity("lifecycle", "stream_event.message_start", "reasoning")
            if nested.get("type") == "content_block_start":
                if block.get("type") == "tool_use":
                    return ProviderActivity(
                        "tool",
                        "stream_event.content_block_start",
                        "started",
                        brief(block.get("name")),
                        tool_call_id=brief(block.get("id")),
                    )
                if block.get("type") == "text":
                    return ProviderActivity(
                        "message",
                        "stream_event.text",
                        message=brief(block.get("text")),
                        public_output=brief(block.get("text"), 1000),
                        message_delta=True,
                    )
                if block.get("type") == "thinking":
                    return ProviderActivity("lifecycle", "stream_event.thinking", "reasoning")
            if delta.get("type") == "text_delta":
                return ProviderActivity(
                    "message",
                    "stream_event.text",
                    message=brief(delta.get("text")),
                    public_output=brief(delta.get("text"), 1000),
                    message_delta=True,
                )
        if event_type in ("assistant", "user"):
            content = object_dict(event.get("message")).get("content")
            if isinstance(content, list):
                for raw in reversed(cast(list[object], content)):
                    block = object_dict(raw)
                    block_type = block.get("type")
                    if block_type == "tool_use":
                        return ProviderActivity(
                            "tool",
                            "assistant.tool_use",
                            "started",
                            brief(block.get("name")),
                            tool_call_id=brief(block.get("id")),
                        )
                    if block_type == "tool_result":
                        state = "failed" if block.get("is_error") is True else "completed"
                        # A tool denied in non-interactive mode only fails that call; the
                        # CLI usually recovers with another tool, so it never wakes the boss.
                        return ProviderActivity(
                            "tool",
                            "user.tool_result",
                            state,
                            tool_call_id=brief(block.get("tool_use_id")),
                        )
                    if block_type == "text" and event_type == "assistant":
                        return ProviderActivity(
                            "message",
                            "assistant.text",
                            message=brief(block.get("text")),
                            public_output=brief(block.get("text"), 1000),
                        )
                    if block_type == "thinking" and event_type == "assistant":
                        return ProviderActivity("lifecycle", "assistant.thinking", "reasoning")
        if event_type == "result":
            # Denied or failed tool calls do not block; only a failed run does.
            failed = event.get("is_error") is True or (
                isinstance(event.get("subtype"), str) and str(event["subtype"]).startswith("error")
            )
            raw_error = event.get("errors") or event.get("error") or event.get("result")
            return ProviderActivity(
                "lifecycle",
                "result",
                brief(event.get("subtype")),
                message=brief(str(raw_error)) if failed and raw_error else None,
                blocking_error="provider_failed" if failed else None,
            )
        return None

    def _system_activity(self, event: dict[str, object]) -> ProviderActivity | None:
        subtype = event.get("subtype")
        if subtype == "api_retry":
            # Only the native error category, never the full error payload.
            return ProviderActivity(
                "retry",
                "system.api_retry",
                "retrying",
                message=brief(event.get("error")),
                blocking_error=(
                    str(event["error"])
                    if event.get("error")
                    in (
                        "authentication_failed",
                        "permission_denied",
                        "insufficient_quota",
                        "billing_error",
                        "invalid_api_key",
                    )
                    else None
                ),
            )
        if subtype == "status":
            # "requesting" precedes each model request, including the one after a tool result.
            # CodeBuddy sends an empty status right after init; it reports no change.
            status = brief(event.get("status"))
            if status is None:
                return None
            return ProviderActivity(
                "lifecycle", "system.status", "reasoning" if status == "requesting" else status
            )
        if subtype == "init":
            # The interactive runtime streams nothing more until the first assistant message.
            return ProviderActivity("lifecycle", "system.init", "reasoning")
        if subtype in ("hook_started", "hook_response"):
            return ProviderActivity("lifecycle", f"system.{subtype}", str(subtype))
        return None

    def _denials_warning(self, denials: list[object]) -> str:
        tools = {
            name
            for denial in denials
            if isinstance(name := object_dict(denial).get("tool_name"), str) and name
        }
        return (
            f"{self.name} denied {len(denials)} tool call(s)"
            + (f" ({', '.join(sorted(tools)[:5])})" if tools else "")
            + " but reported success; the task may be incomplete. Choose a permission tier "
            "for this CLI in the AgentNave App, or pass permission options explicitly."
        )

    def quota_reset(self, stdout: bytes, stderr: bytes, now: datetime) -> datetime | None:
        events = parse_json_lines(stdout.decode(errors="replace"))
        errors = [event for event in events if event.get("type") in ("result",)]
        for event in reversed(errors):
            if reset := parse_reset(json.dumps(event, ensure_ascii=False), now):
                return reset
        return parse_reset(stderr.decode(errors="replace"), now)

    def usage_query(self, model: str | None) -> UsageQuery | None:
        return UsageQuery(
            (self.executable_path(), "-p", "/usage", "--no-session-persistence"),
            lambda output, now: claude_reset(output.decode(errors="replace"), model, now),
            unset_env=self.host_session_env,
        )

    def account_warnings(self, environment: Mapping[str, str]) -> list[str]:
        if self.account_env is None:
            return []
        names = [name for name in _LOGIN_OVERRIDES if environment.get(name, "").strip()]
        base_url = environment.get("ANTHROPIC_BASE_URL", "").strip()
        if base_url and base_url.rstrip("/") != _DEFAULT_BASE_URL:
            names.append("ANTHROPIC_BASE_URL")
        if not names:
            return []
        return [
            f"{', '.join(names)} {'is' if len(names) == 1 else 'are'} set in the environment, "
            "so Claude Code may use it instead of this account's stored login and bill that "
            "channel; unset it for the account's own subscription"
        ]

    def event_session_id(self, event: dict[str, object]) -> str | None:
        return session_field(event, "session_id")

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        stdout_text = stdout.decode(errors="replace").strip()
        events = parse_json_lines(stdout_text)
        payload = next(
            (event for event in reversed(events) if event.get("type") == "result"),
            None,
        )

        if payload is None:
            session_id = next(
                (
                    value
                    for event in reversed(events)
                    if isinstance(value := event.get("session_id"), str)
                ),
                None,
            )
            return ParsedProviderResult(
                InvocationStatus.FAILED,
                "",
                session_id,
                error_message=f"{self.name} stream ended without a result event",
            )

        raw_output = payload.get("result", "")
        output = raw_output if isinstance(raw_output, str) else str(raw_output)
        session_id = payload.get("session_id")
        is_error = bool(payload.get("is_error", False))
        subtype = payload.get("subtype")
        stop_reason = payload.get("stop_reason")
        errors = payload.get("errors", payload.get("error"))
        permission_denials = payload.get("permission_denials")
        raw_warnings = payload.get("warnings")
        runtime_warnings = (
            tuple(w for w in cast(list[object], raw_warnings) if isinstance(w, str))
            if isinstance(raw_warnings, list)
            else ()
        )

        raw_usage = object_dict(payload.get("usage"))
        usage = token_usage(
            input_tokens=raw_usage.get("input_tokens"),
            output_tokens=raw_usage.get("output_tokens"),
            cached_input_tokens=raw_usage.get(
                "cache_read_input_tokens", raw_usage.get("cached_input_tokens")
            ),
            reasoning_output_tokens=raw_usage.get("reasoning_output_tokens"),
            total_tokens=raw_usage.get("total_tokens"),
            cost_usd=payload.get("total_cost_usd", payload.get("cost_usd")),
        )

        if not isinstance(session_id, str):
            session_id = None
        has_permission_denials = False
        if isinstance(permission_denials, list):
            has_permission_denials = len(cast(list[object], permission_denials)) > 0
        structured_error = isinstance(subtype, str) and subtype.startswith("error")
        refused = isinstance(stop_reason, str) and stop_reason.lower() == "refusal"
        # A run the CLI reports as successful stays successful even if some tool calls were
        # denied on the way: the model may have finished the task another way.
        if returncode == 0 and not is_error and not structured_error and not refused:
            denials = (
                cast(list[object], permission_denials)
                if has_permission_denials
                else [
                    event["permission_denial"] for event in events if "permission_denial" in event
                ]
            )
            warnings = runtime_warnings + ((self._denials_warning(denials),) if denials else ())
            return ParsedProviderResult(
                InvocationStatus.SUCCEEDED, output, session_id, warnings=warnings, usage=usage
            )

        if refused:
            message = f"{self.name} refused the request"
            status = InvocationStatus.BLOCKED
        elif has_permission_denials:
            message = f"{self.name} requires permission for one or more tool calls"
            status = InvocationStatus.BLOCKED
        else:
            raw_error = errors or subtype or output
            if raw_error == "success" and output:
                raw_error = output
            message = error_summary(
                str(raw_error or ""), f"{self.name} exited with status {returncode}"
            )
            status = (
                InvocationStatus.BLOCKED
                if message.lower().startswith("not logged in")
                else failure_status(message)
            )
        return ParsedProviderResult(
            status, output, session_id, message, runtime_warnings, usage=usage
        )
