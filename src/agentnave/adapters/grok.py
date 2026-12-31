"""Transparent Grok CLI adapter."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path

from agentnave.adapters.base import (
    AdapterHooks,
    ParsedProviderResult,
    PreparedCommand,
    brief,
    clean_model,
    error_summary,
    failure_status,
    object_dict,
    option_args,
    parse_json_lines,
    parse_json_object,
)
from agentnave.models import (
    InvocationRequest,
    InvocationStatus,
    ProviderActivity,
    TokenUsage,
    token_usage,
)
from agentnave.temp_dir import usable_temp_dir


def _capture_line(line: bytes) -> bytes:
    event = parse_json_object(line.decode(errors="replace"))
    if event is None:
        return b""
    if event.get("type") in ("text", "end", "error"):
        return line + b"\n"
    # Keep the response boundary used by _last_text_block, not tool/image payloads.
    return b'{"type":"boundary"}\n'


def _first_present(mapping: dict[str, object], *keys: str) -> object:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _grok_usage(payload: dict[str, object]) -> TokenUsage | None:
    top_cost = _first_present(payload, "total_cost_usd", "costUSD", "cost_usd")
    raw = object_dict(payload.get("usage"))
    if raw:
        parsed = token_usage(
            input_tokens=_first_present(raw, "input_tokens", "inputTokens", "prompt_tokens"),
            output_tokens=_first_present(raw, "output_tokens", "outputTokens", "completion_tokens"),
            cached_input_tokens=_first_present(
                raw, "cached_input_tokens", "cachedInputTokens", "cacheReadInputTokens"
            ),
            reasoning_output_tokens=_first_present(
                raw, "reasoning_output_tokens", "reasoningOutputTokens", "reasoningTokens"
            ),
            total_tokens=_first_present(raw, "total_tokens", "totalTokens"),
            cost_usd=_first_present(raw, "cost_usd", "costUSD")
            if _first_present(raw, "cost_usd", "costUSD") is not None
            else top_cost,
        )
        if parsed is not None:
            return parsed
    model_usage = object_dict(payload.get("modelUsage"))
    if not model_usage:
        return token_usage(cost_usd=top_cost)
    sums: dict[str, int] = {}
    cost_total: float | None = None
    int_fields = (
        ("input_tokens", ("input_tokens", "inputTokens", "prompt_tokens")),
        ("output_tokens", ("output_tokens", "outputTokens", "completion_tokens")),
        (
            "cached_input_tokens",
            ("cached_input_tokens", "cachedInputTokens", "cacheReadInputTokens"),
        ),
        (
            "reasoning_output_tokens",
            ("reasoning_output_tokens", "reasoningOutputTokens", "reasoningTokens"),
        ),
        ("total_tokens", ("total_tokens", "totalTokens")),
    )
    for entry in model_usage.values():
        item = object_dict(entry)
        if not item:
            continue
        for target, keys in int_fields:
            val = _first_present(item, *keys)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                sums[target] = sums.get(target, 0) + val
        cost_val = _first_present(item, "costUSD", "cost_usd")
        if isinstance(cost_val, (int, float)) and not isinstance(cost_val, bool) and cost_val >= 0:
            cost_total = (cost_total or 0.0) + float(cost_val)
    return token_usage(
        input_tokens=sums.get("input_tokens"),
        output_tokens=sums.get("output_tokens"),
        cached_input_tokens=sums.get("cached_input_tokens"),
        reasoning_output_tokens=sums.get("reasoning_output_tokens"),
        total_tokens=sums.get("total_tokens"),
        cost_usd=cost_total if cost_total is not None else top_cost,
    )


def _last_text_block(events: list[dict[str, object]]) -> str:
    last = ""
    current: list[str] = []
    for event in events:
        data = event.get("data")
        if event.get("type") == "text" and isinstance(data, str):
            current.append(data)
        elif current:
            last = "".join(current)
            current.clear()
    return "".join(current) or last


class GrokAdapter(AdapterHooks):
    name = "grok"
    options_description = "permission_mode, agent, max_turns, sandbox"
    _options = {
        "model": "--model",
        "effort": "--reasoning-effort",
        "permission_mode": "--permission-mode",
        "agent": "--agent",
        "max_turns": "--max-turns",
        "sandbox": "--sandbox",
    }

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        return option_args(request, self._options)

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        options = self.option_args(request)
        if request.mcp_bridge is not None and "agent" in request.provider_options:
            raise ValueError(
                "grok specialist MCP bridge cannot be combined with provider option 'agent'"
            )
        prompt = request.prompt.encode()
        fd, raw_path = tempfile.mkstemp(
            prefix="agentnave-prompt-", suffix=".txt", dir=usable_temp_dir()
        )
        path = Path(raw_path)
        cleanup: list[Path] = [path]
        try:
            with os.fdopen(fd, "wb") as prompt_file:
                prompt_file.write(prompt)
            agent_args: list[str] = []
            if request.mcp_bridge is not None:
                cmd, bridge_args = request.mcp_bridge.bridge_command()
                servers = json.dumps(
                    [
                        {
                            "name": request.mcp_bridge.server_name,
                            "command": cmd,
                            "args": list(bridge_args),
                            "env": [],
                        }
                    ],
                    ensure_ascii=False,
                )
                agent_doc = (
                    "---\n"
                    f"name: {request.mcp_bridge.server_name}\n"
                    "description: AgentNave specialist MCP bridge\n"
                    f"mcpServers: {servers}\n"
                    "---\n"
                )
                afd, raw_agent = tempfile.mkstemp(
                    prefix="agentnave-grok-agent-", suffix=".md", dir=usable_temp_dir()
                )
                agent_path = Path(raw_agent)
                cleanup.append(agent_path)
                with os.fdopen(afd, "w", encoding="utf-8") as agent_file:
                    agent_file.write(agent_doc)
                agent_args = ["--agent", str(agent_path)]
        except Exception:
            for item in cleanup:
                item.unlink(missing_ok=True)
            raise
        argv = [
            self.executable_path(),
            "--prompt-file",
            str(path),
            "--output-format",
            "streaming-json",
            "--verbatim",
            "--cwd",
            str(request.cwd),
        ]
        # Grok reports the session only in its final event; naming a new one up front keeps it
        # when the run is cancelled or fails before then.
        session_id = request.session_id or str(uuid.uuid4())
        if request.session_id is not None:
            argv.append(f"--resume={request.session_id}")
        else:
            argv.append(f"--session-id={session_id}")
        argv.extend(options)
        argv.extend(agent_args)
        return PreparedCommand(
            tuple(argv),
            request.cwd,
            cleanup_paths=tuple(cleanup),
            capture_line=_capture_line,
            session_id=session_id,
        )

    def event_model(self, event: dict[str, object]) -> str | None:
        # Grok reports no model per message; its final usage lists every model it called.
        # Only a single entry is unambiguous: subagents may add other models.
        usage = object_dict(event.get("modelUsage")) if event.get("type") == "end" else {}
        return clean_model(next(iter(usage))) if len(usage) == 1 else None

    def activity(self, event: dict[str, object]) -> ProviderActivity | None:
        event_type = event.get("type")
        if event_type in ("tool_call", "tool_call_update"):
            if event_type == "tool_call_update" and not brief(event.get("status")):
                return None
            return ProviderActivity(
                "tool",
                str(event_type),
                brief(event.get("status")),
                brief(event.get("toolName")),
                tool_call_id=brief(event.get("toolCallId")),
            )
        if event_type == "text":
            return ProviderActivity(
                "message",
                "text",
                message=brief(event.get("data")),
                message_delta=True,
                public_output=brief(event.get("data"), 1000),
            )
        if event_type == "thought":
            return ProviderActivity("lifecycle", "thought", "reasoning")
        if event_type == "end":
            return ProviderActivity("lifecycle", "end", brief(event.get("stopReason")))
        if event_type == "error":
            return ProviderActivity(
                "lifecycle",
                "error",
                "error",
                message=brief(event.get("message") or event.get("error")),
                blocking_error="provider_failed",
            )
        return None

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        stdout_text = stdout.decode(errors="replace").strip()
        events = parse_json_lines(stdout_text)
        output = _last_text_block(events)
        payload = next(
            (event for event in reversed(events) if event.get("type") in ("end", "error")),
            None,
        )

        if payload is None:
            return ParsedProviderResult(
                InvocationStatus.FAILED,
                "",
                None,
                "grok stream ended without a terminal event",
            )

        session_id = payload.get("session_id", payload.get("sessionId"))
        explicit_error = payload.get("error")
        stop_reason = payload.get("stopReason", payload.get("stop_reason"))
        if payload.get("type") == "error":
            explicit_error = payload.get("message", explicit_error or "grok reported an error")

        if not isinstance(session_id, str):
            session_id = None
        normal_stop = stop_reason is None or (
            isinstance(stop_reason, str) and stop_reason.replace("_", "").lower() == "endturn"
        )
        usage = _grok_usage(payload)
        if returncode == 0 and not explicit_error and normal_stop:
            return ParsedProviderResult(InvocationStatus.SUCCEEDED, output, session_id, usage=usage)

        raw_message = str(
            explicit_error
            or (f"grok stopped with reason {stop_reason}" if not normal_stop else "")
            or output
            or f"grok exited with status {returncode}"
        )
        message = error_summary(raw_message, f"grok exited with status {returncode}")
        status = (
            InvocationStatus.BLOCKED
            if isinstance(stop_reason, str) and stop_reason.lower() == "refusal"
            else failure_status(message)
        )
        return ParsedProviderResult(status, output, session_id, message, usage=usage)
