"""Transparent Google Antigravity CLI adapter."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from typing import Literal, cast

from agentnave.adapters.base import (
    AdapterHooks,
    ParsedProviderResult,
    PreparedCommand,
    UsageQuery,
    brief,
    error_summary,
    failure_status,
    object_dict,
    parse_json_lines,
    parse_json_object,
)
from agentnave.adapters.usage_reset import antigravity_reset
from agentnave.background_tasks import BackgroundTasksState, parse_background_tasks_event
from agentnave.models import InvocationRequest, InvocationStatus, ProviderActivity
from agentnave.t3_env import t3_injected_env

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


class AntigravityAdapter(AdapterHooks):
    name = "antigravity"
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
        "agent, mode, project, sandbox (boolean), dangerously_skip_permissions (boolean; must be "
        "true: agy runs only in its interactive runtime, which answers no permission dialog)"
    )
    _options = {
        "model": "--model",
        "effort": "--effort",
        "agent": "--agent",
        "mode": "--mode",
        "project": "--project",
        "sandbox": "--sandbox",
        "dangerously_skip_permissions": "--dangerously-skip-permissions",
    }
    _boolean_options = {"sandbox", "dangerously_skip_permissions"}
    retired_options = frozenset(
        {"restricted_tools", "interactive", "print_timeout", "disable_slash_commands"}
    )

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        """Only the interactive runtime, with permissions skipped (ADR-0072, ADR-0136): it
        answers no permission dialog. The App's permission tier supplies the option."""
        options = self.option_args(request)
        if request.provider_options.get("dangerously_skip_permissions") is not True:
            raise ValueError("antigravity needs dangerously_skip_permissions=true")
        argv = [sys.executable, "-I", "-m", "agentnave.agy_tui", "--agy", self.executable_path()]
        if request.session_id is not None:
            argv.extend(("--conversation", request.session_id))
        argv.extend(("--", *options))
        prompt = json.dumps({"prompt": request.prompt}, ensure_ascii=False) + "\n"
        return PreparedCommand(
            tuple(argv),
            request.cwd,
            prompt.encode(),
            capture_line=_result_capture(),
            unset_env=_antigravity_unset_env(),
            temp_dir_env="AGENTNAVE_AGY_TMP" if os.name == "nt" else None,
            model_from_result_only=True,
        )

    def event_model(self, event: dict[str, object]) -> str | None:
        # The runtime names the model in its result.
        if event.get("event") == "agentnave_background_tasks":
            model = event.get("model")
            return model if isinstance(model, str) and model else None
        if event.get("event") != "result":
            return None
        model = object_dict(event.get("result")).get("model")
        return model if isinstance(model, str) and model else None

    def background_tasks_event(self, event: dict[str, object]) -> BackgroundTasksState | None:
        if event.get("event") != "agentnave_background_tasks":
            return None
        return parse_background_tasks_event(event)

    def usage_query(self, model: str | None) -> UsageQuery | None:
        # The runtime's quota panel, printed as print mode's rows (ADR-0136).
        argv = (sys.executable, "-I", "-m", "agentnave.agy_tui", "--usage")
        return UsageQuery(
            (*argv, "--agy", self.executable_path()),
            lambda output, now: antigravity_reset(output.decode(errors="replace"), model, now),
            unset_env=_antigravity_unset_env(),
            timeout=45.0,
        )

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
                tool_call_id=str(index) if isinstance(index, int) else None,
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
        if (
            returncode == 0
            and ((normalized_status == "SUCCESS" and not explicit_error) or turn_answered)
            and not blocked_by_stderr
        ):
            return ParsedProviderResult(
                InvocationStatus.SUCCEEDED, output, session_id, warnings=warnings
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
        if normalized_status in {"CANCELED", "INTERRUPTED"}:
            status = InvocationStatus.CANCELLED
        elif normalized_status == "WAITING" or blocked_by_stderr:
            status = InvocationStatus.BLOCKED
        else:
            status = failure_status(message)
        return ParsedProviderResult(status, output, session_id, message, warnings)

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        options = dict(request.provider_options)
        unknown = sorted(set(options) - set(self._options))
        if unknown:
            raise ValueError(f"unsupported antigravity options: {', '.join(unknown)}")
        # A missing value is checked in prepare(), once the permission tier has been applied.
        if options.get("dangerously_skip_permissions") is False:
            raise ValueError("antigravity needs dangerously_skip_permissions=true")
        args: list[str] = []
        for key, value in options.items():
            flag = self._options[key]
            if key in self._boolean_options:
                if not isinstance(value, bool):
                    raise ValueError(f"antigravity option {key} must be boolean")
                args.append(f"{flag}={str(value).lower()}")
            else:
                args.extend((flag, str(value).lower() if isinstance(value, bool) else str(value)))
        return tuple(args)
