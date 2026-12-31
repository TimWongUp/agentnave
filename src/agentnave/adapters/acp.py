"""Shared ACP (Agent Client Protocol) base adapter and generic custom ACP adapter."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import cast

from agentnave.acp_core.protocol import TURN_OPTIONS
from agentnave.acp_profiles import DEFAULT_RESUME_METHOD, load_acp_profiles, resolve_acp_profile
from agentnave.adapters.base import (
    AdapterHooks,
    ParsedProviderResult,
    PreparedCommand,
    brief,
    error_summary,
    failure_status,
    object_dict,
    parse_json_lines,
    parse_json_object,
    resolve_executable,
    session_field,
)
from agentnave.models import InvocationRequest, InvocationStatus, ProviderActivity, token_usage
from agentnave.native_prompts import NativePrompt, encode_answer, mask_secrets, prompt_from_event
from agentnave.timeline import Update

PERMISSION_MODES = frozenset({"ask", "allow_all", "deny_all"})
_BASE_OPTIONS = frozenset({*TURN_OPTIONS, "permission_mode"})


def _compact(value: dict[str, object]) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _result_capture() -> Callable[[bytes], bytes]:
    """Retain result envelopes, session id changes, and step boundaries without buffering full deltas."""
    last_session: str | None = None
    last_step: bytes | None = None

    def capture(line: bytes) -> bytes:
        nonlocal last_session, last_step
        event = parse_json_object(line.decode(errors="replace"))
        if event is None:
            return b""
        if event.get("event") == "result":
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
            record = _compact({"event": "step_update", "step_update": compact})
            if record != last_step:
                last_step = record
                retained += record + b"\n"
        return retained

    return capture


class AcpBaseAdapter(AdapterHooks):
    """Base adapter driving any standard ACP CLI via ``python -m agentnave.acp_core``."""

    options_description = "permission_mode (ask, allow_all, deny_all)"
    _options: frozenset[str] = _BASE_OPTIONS

    def _acp_command(
        self, request: InvocationRequest
    ) -> tuple[tuple[str, ...], Mapping[str, str], str]:
        """Return (command_argv, extra_env, resume_method) for the downstream ACP CLI."""
        return (self.executable_path(),), {}, DEFAULT_RESUME_METHOD

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        options = request.provider_options
        unknown = sorted(set(options) - self._options)
        if unknown:
            raise ValueError(f"unsupported {self.name} options: {', '.join(unknown)}")
        for key, value in options.items():
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{self.name} option {key} must be a non-empty string")
        if "permission_mode" in options and options["permission_mode"] not in PERMISSION_MODES:
            allowed = ", ".join(sorted(PERMISSION_MODES))
            raise ValueError(
                f"unsupported {self.name} permission_mode: {options['permission_mode']!r} (allowed: {allowed})"
            )
        return ()

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        self.option_args(request)
        selected = request.provider_options
        cmd_argv, extra_env, resume_method = self._acp_command(request)

        helper: list[str] = [sys.executable, "-I", "-m", "agentnave.acp_core", "--one-shot"]
        if "permission_mode" in selected:
            helper.extend(["--permission-mode", str(selected["permission_mode"])])
        if resume_method != DEFAULT_RESUME_METHOD:
            helper.extend(["--resume-method", resume_method])
        for name in TURN_OPTIONS:
            if name in selected:
                helper.extend(["--turn-option", name])

        turn: dict[str, object] = {
            "prompt": request.prompt,
            "cwd": str(request.cwd),
            "session_id": request.session_id,
            **{name: selected[name] for name in TURN_OPTIONS if name in selected},
        }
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

        return PreparedCommand(
            (*helper, "--", *cmd_argv),
            request.cwd,
            (json.dumps(turn, ensure_ascii=False) + "\n").encode(),
            capture_line=_result_capture(),
            keep_stdin_open=True,
            extra_env=dict(extra_env),
            model_from_result_only=True,
        )

    def can_answer_questions(self, request: InvocationRequest) -> bool:
        return True

    def prompt_event(self, event: dict[str, object]) -> NativePrompt | None:
        return prompt_from_event(event)

    def encode_prompt_answer(self, answer: dict[str, object]) -> bytes:
        return encode_answer(answer)

    def terminal_event(self, event: dict[str, object]) -> bool:
        return event.get("event") == "result"

    def launch_ready_event(self, event: dict[str, object]) -> bool:
        return event.get("event") == "init"

    def event_model(self, event: dict[str, object]) -> str | None:
        if event.get("event") == "session_model":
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

    def event_session_id(self, event: dict[str, object]) -> str | None:
        return session_field(event, "conversation_id")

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
        if event_type == "init":
            return ProviderActivity("lifecycle", "init", "reasoning")
        if event_type == "result":
            return ProviderActivity(
                "lifecycle",
                "result",
                brief(object_dict(event.get("result")).get("status")),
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
        if step_type in ("thinking", "planning", "thought"):
            return ProviderActivity("lifecycle", f"step_update.{step_type}", "reasoning")
        return None

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        stdout_text = stdout.decode(errors="replace").strip()
        stderr_text = mask_secrets(stderr.decode(errors="replace").strip())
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
            message = mask_secrets(
                error_summary(stderr_text, f"{self.name} stream ended without a valid result event")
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
        if not isinstance(session_id, str) or not session_id:
            session_id = stream_session_id

        provider_status = payload.get("status")
        normalized_status = provider_status.upper() if isinstance(provider_status, str) else None
        explicit_error = payload.get("error")
        raw_warnings = payload.get("warnings")
        warnings = (
            tuple(w for w in cast(list[object], raw_warnings) if isinstance(w, str))
            if isinstance(raw_warnings, list)
            else ()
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

        if returncode == 0 and normalized_status == "SUCCESS" and not explicit_error:
            return ParsedProviderResult(
                InvocationStatus.SUCCEEDED, output, session_id, warnings=warnings, usage=usage
            )

        if normalized_status is None:
            status_message = f"{self.name} result omitted status"
        elif normalized_status != "SUCCESS":
            status_message = f"{self.name} stopped with status {provider_status}"
        else:
            status_message = ""
        raw_message = str(
            explicit_error
            or stderr_text
            or status_message
            or (output if returncode == 0 else "")
            or f"{self.name} exited with status {returncode}"
        )
        message = mask_secrets(
            error_summary(raw_message, f"{self.name} exited with status {returncode}")
        )
        if normalized_status in {"CANCELED", "CANCELLED", "INTERRUPTED"}:
            status = InvocationStatus.CANCELLED
        elif normalized_status in {"WAITING", "BLOCKED"}:
            status = InvocationStatus.BLOCKED
        else:
            status = failure_status(message)
        return ParsedProviderResult(status, output, session_id, message, warnings, usage=usage)

    def parse_prepared(
        self, prepared: PreparedCommand, returncode: int, stdout: bytes, stderr: bytes
    ) -> ParsedProviderResult:
        result = self.parse(returncode, stdout, stderr)
        secret_items: list[str] = []
        for key, val in prepared.extra_env.items():
            if len(val) >= 6 and re.search(
                r"TOKEN|SECRET|PASSWORD|PASSWD|PASS|KEY|CREDENTIAL|AUTH|COOKIE|SESSION|BEARER|PRIVATE|CERT",
                key,
                re.I,
            ):
                secret_items.append(val)
                collapsed = " ".join(val.split())
                if collapsed and collapsed != val and len(collapsed) >= 6:
                    secret_items.append(collapsed)
        secrets = sorted(set(secret_items), key=len, reverse=True)
        if not secrets:
            return result

        def _scrub(text: str) -> str:
            for secret in secrets:
                if secret in text:
                    text = text.replace(secret, "[REDACTED]")
            return text

        return ParsedProviderResult(
            result.status,
            _scrub(result.output),
            result.session_id,
            _scrub(result.error_message) if result.error_message is not None else None,
            tuple(_scrub(w) for w in result.warnings),
            usage=result.usage,
        )


def _expand_command_exe(exe: str) -> str:
    expanded = os.path.expanduser(exe)
    if os.path.sep in expanded or (os.path.altsep and os.path.altsep in expanded):
        return os.path.abspath(expanded)
    return resolve_executable(expanded)


def _executable_exists(exe: str) -> bool:
    expanded = os.path.expanduser(exe)
    if os.path.sep in expanded or (os.path.altsep and os.path.altsep in expanded):
        return Path(os.path.abspath(expanded)).is_file()
    return shutil.which(expanded) is not None or resolve_executable(expanded) != expanded


def acp_profile_unavailable_reason(profile_id: str | None) -> str | None:
    """Return an unavailability reason for a specific ACP profile candidate, or None when usable."""
    try:
        profile = resolve_acp_profile(profile_id)
    except ValueError as exc:
        return str(exc)
    if profile is None:
        return None if GenericAcpAdapter().is_installed() else "CLI is not installed"
    if not _executable_exists(profile.command[0]):
        return f"ACP profile {profile.id!r} executable is not installed"
    return None


class GenericAcpAdapter(AcpBaseAdapter):
    """Generic custom ACP CLI worker adapter backed by ``<data_root>/acp.json`` (ADR-0183)."""

    name = "acp"
    executable_name = "acp"
    options_description = "profile (configured ACP profile id from acp.json), permission_mode (ask, allow_all, deny_all)"
    _options = frozenset({*_BASE_OPTIONS, "profile"})

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        super().option_args(request)
        if "profile" in request.provider_options:
            profile_id = str(request.provider_options["profile"]).strip()
            resolve_acp_profile(profile_id)
        return ()

    def _acp_command(
        self, request: InvocationRequest
    ) -> tuple[tuple[str, ...], Mapping[str, str], str]:
        raw_profile = request.provider_options.get("profile")
        profile_id = str(raw_profile).strip() if isinstance(raw_profile, str) else None
        profile = resolve_acp_profile(profile_id)
        if profile is None:
            return (self.executable_path(),), {}, DEFAULT_RESUME_METHOD
        exe = _expand_command_exe(profile.command[0])
        return (exe, *profile.command[1:]), dict(profile.env), profile.resume_method

    def is_installed(self) -> bool:
        try:
            doc = load_acp_profiles()
        except ValueError:
            doc = None
        if doc is not None and doc.profiles:
            return any(_executable_exists(profile.command[0]) for profile in doc.profiles.values())
        return super().is_installed()
