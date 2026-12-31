"""Pi Coding Agent adapter over `pi --mode rpc` (ADR-0148)."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import cast

from agentnave.adapters.base import (
    AdapterHooks,
    ParsedProviderResult,
    PreparedCommand,
    SteerAck,
    brief,
    encode_steer_frame,
    error_summary,
    failure_status,
    object_dict,
    option_args,
    parse_json_lines,
    parse_json_object,
    parse_steer_ack_event,
    session_field,
)
from agentnave.models import (
    InvocationRequest,
    InvocationStatus,
    ProviderActivity,
    token_usage,
)
from agentnave.native_sessions import message_model
from agentnave.temp_dir import usable_temp_dir
from agentnave.timeline import Update

# Pi reports this on stderr before asking on stdin whether to fork another project's session;
# the RPC helper's first command declines it.
_FOREIGN_SESSION = re.compile(r"Session found in different project: ([^\n\x1b]*)")
# These events repeat whole-run messages or tool results and never decide the final reply.
_SKIPPABLE_OVERSIZED = (
    b'{"type":"agent_end"',
    b'{"type":"turn_end"',
    b'{"type":"tool_execution_',
)


def _text(message: dict[str, object]) -> str:
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    return "".join(
        str(block["text"])
        for item in cast(list[object], content)
        if (block := object_dict(item)).get("type") == "text" and isinstance(block.get("text"), str)
    )


def _capture_line(line: bytes) -> bytes:
    event = parse_json_object(line.decode(errors="replace"))
    if event is None:
        return b""
    kind = event.get("type")
    if kind == "session":
        kept = {"type": kind, "id": event.get("id")}
    elif kind == "message_end" and object_dict(event.get("message")).get("role") == "assistant":
        message = object_dict(event.get("message"))
        msg_payload: dict[str, object] = {
            "role": "assistant",
            "content": [{"type": "text", "text": _text(message)}],
            "stopReason": message.get("stopReason"),
            "errorMessage": message.get("errorMessage"),
        }
        if raw_usage := object_dict(message.get("usage")):
            msg_payload["usage"] = raw_usage
        kept = {"type": kind, "message": msg_payload}
    elif kind == "agent_end":
        kept = {"type": kind}
    elif kind == "agent_settled":
        kept = {"type": kind, "aborted": event.get("aborted")}
    else:
        return b""
    return json.dumps(kept).encode() + b"\n"


_RETRY_EVENTS = frozenset(
    {
        "auto_retry_start",
        "auto_retry_end",
        "summarization_retry_scheduled",
        "summarization_retry_attempt_start",
        "summarization_retry_finished",
    }
)


class PiAdapter(AdapterHooks):
    name = "pi"
    options_description = "provider (model backend; requires model), tools"
    _options = {
        "model": "--model",
        "effort": "--thinking",
        "provider": "--provider",
        "tools": "--tools",
    }

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        return option_args(request, self._options)

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        argv = [self.executable_path(), "--mode", "rpc"]
        if request.session_id is not None:
            argv.extend(("--session", request.session_id))
        argv.extend(self.option_args(request))
        cleanup: tuple[Path, ...] = ()
        if request.mcp_bridge is not None:
            cmd, bridge_args = request.mcp_bridge.bridge_command()
            config = json.dumps(
                {"command": cmd, "args": list(bridge_args), "exposure": "direct"},
                ensure_ascii=False,
            )
            server = json.dumps(request.mcp_bridge.server_name, ensure_ascii=False)
            script = f"export default function (pi) {{\n  pi.registerMcpServer({server}, {config});\n}}\n"
            fd, raw_path = tempfile.mkstemp(
                prefix="agentnave-pi-mcp-", suffix=".mjs", dir=usable_temp_dir()
            )
            ext_path = Path(raw_path)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(script)
            except Exception:
                ext_path.unlink(missing_ok=True)
                raise
            argv.extend(("-e", str(ext_path)))
            cleanup = (ext_path,)
        helper = (sys.executable, "-I", "-m", "agentnave.pi_rpc")
        return PreparedCommand(
            (*helper, "--", *argv),
            request.cwd,
            stdin=(json.dumps({"prompt": request.prompt}, ensure_ascii=False) + "\n").encode(),
            cleanup_paths=cleanup,
            capture_line=_capture_line,
            skip_oversized_line=lambda head: head.startswith(_SKIPPABLE_OVERSIZED),
            keep_stdin_open=True,
        )

    def supports_steer(self, request: InvocationRequest) -> bool:
        return True

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes:
        return encode_steer_frame(message, steer_id=steer_id, turn_seq=turn_seq)

    def steer_ack_event(self, event: dict[str, object]) -> SteerAck | None:
        return parse_steer_ack_event(event)

    def event_model(self, event: dict[str, object]) -> str | None:
        if event.get("type") != "message_end":
            return None
        return message_model(object_dict(event.get("message")))

    def timeline(
        self, event: dict[str, object], activity: ProviderActivity | None
    ) -> Iterable[Update]:
        kind = event.get("type")
        if kind == "message_update":
            delta = object_dict(event.get("assistantMessageEvent"))
            if delta.get("type") == "text_delta" and isinstance(text := delta.get("delta"), str):
                yield Update("assistant", op="append", state="running", data={"text": text})
                return
            if delta.get("type") == "thinking_end":
                yield Update("thinking", op="finish", state="succeeded")
                return
        if kind == "message_end":
            message = object_dict(event.get("message"))
            if message.get("role") != "assistant":
                return
            if text := _text(message):
                yield Update(
                    "assistant",
                    op="finish",
                    state="failed" if activity else "succeeded",
                    data={"text": text},
                )
            if usage := object_dict(message.get("usage")):
                yield Update(
                    "usage",
                    data={
                        "scope": "message",
                        "input_tokens": usage.get("input"),
                        "output_tokens": usage.get("output"),
                        "total_tokens": usage.get("totalTokens"),
                    },
                )
        yield from super().timeline(event, activity)

    def activity(self, event: dict[str, object]) -> ProviderActivity | None:
        kind = event.get("type")
        if kind == "message_update":
            delta = object_dict(event.get("assistantMessageEvent"))
            if delta.get("type") == "thinking_start":
                return ProviderActivity("lifecycle", "thinking_start", "reasoning")
            if delta.get("type") == "text_delta":
                return ProviderActivity(
                    "message",
                    "text_delta",
                    message=brief(delta.get("delta")),
                    message_delta=True,
                    public_output=brief(delta.get("delta"), 1000),
                )
        if kind in ("tool_execution_start", "tool_execution_end"):
            return ProviderActivity(
                "tool",
                str(kind),
                "running"
                if kind == "tool_execution_start"
                else "error"
                if event.get("isError") is True
                else "completed",
                brief(event.get("toolName")),
                tool_call_id=brief(event.get("toolCallId")),
            )
        if kind == "message_end":
            message = object_dict(event.get("message"))
            if message.get("role") == "assistant" and message.get("stopReason") in (
                "error",
                "aborted",
            ):
                return ProviderActivity("lifecycle", "message_end", "error")
        if kind == "agent_end":
            state = "retrying" if event.get("willRetry") is True else "completed"
            return ProviderActivity("lifecycle", "agent_end", state)
        return None

    def is_progress(self, event: dict[str, object], activity: ProviderActivity | None) -> bool:
        # A failed attempt and the retry bookkeeping around it say nothing moved.
        kind = event.get("type")
        if kind == "agent_end" and event.get("willRetry") is True:
            return False
        if kind in _RETRY_EVENTS:
            return False
        if kind == "message_end":
            message = object_dict(event.get("message"))
            if message.get("role") == "assistant" and message.get("stopReason") in (
                "error",
                "aborted",
            ):
                return False
        return super().is_progress(event, activity)

    def event_session_id(self, event: dict[str, object]) -> str | None:
        return session_field(event, "id") if event.get("type") == "session" else None

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        events = parse_json_lines(stdout.decode(errors="replace"))
        session_id = next(
            (
                value
                for event in events
                if event.get("type") == "session" and isinstance(value := event.get("id"), str)
            ),
            None,
        )
        message = next(
            (
                object_dict(event.get("message"))
                for event in reversed(events)
                if event.get("type") == "message_end"
                and object_dict(event.get("message")).get("role") == "assistant"
            ),
            object_dict(None),
        )
        output = _text(message)
        stop_reason = message.get("stopReason")
        last = events[-1] if events else {}
        # agent_settled follows agent_end; either may be the last retained completion marker.
        complete = last.get("type") == "agent_end" or (
            last.get("type") == "agent_settled" and last.get("aborted") is not True
        )
        sums: dict[str, int] = {}
        cost_total: float | None = None
        for event in events:
            if event.get("type") != "message_end":
                continue
            msg = object_dict(event.get("message"))
            if msg.get("role") != "assistant":
                continue
            raw_usage = object_dict(msg.get("usage"))
            if not raw_usage:
                continue
            for dst, keys in (
                ("input_tokens", ("input", "input_tokens")),
                ("output_tokens", ("output", "output_tokens")),
                ("cached_input_tokens", ("cacheRead", "cached_input_tokens")),
                ("total_tokens", ("totalTokens", "total_tokens")),
            ):
                for key in keys:
                    val = raw_usage.get(key)
                    if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                        sums[dst] = sums.get(dst, 0) + val
                        break
            cost_obj = object_dict(raw_usage.get("cost"))
            cost_val = cost_obj.get("total") if cost_obj else raw_usage.get("cost_usd")
            if (
                isinstance(cost_val, (int, float))
                and not isinstance(cost_val, bool)
                and cost_val >= 0
            ):
                cost_total = (cost_total or 0.0) + float(cost_val)
        usage = token_usage(
            input_tokens=sums.get("input_tokens"),
            output_tokens=sums.get("output_tokens"),
            cached_input_tokens=sums.get("cached_input_tokens"),
            total_tokens=sums.get("total_tokens"),
            cost_usd=cost_total,
        )
        foreign = _FOREIGN_SESSION.search(stderr.decode(errors="replace"))
        if foreign is not None:
            error = error_summary(
                f"pi session belongs to another working directory ({foreign.group(1).strip()}); "
                "continue it from that cwd",
                "pi session belongs to another working directory",
            )
            return ParsedProviderResult(
                InvocationStatus.FAILED, output, session_id, error, usage=usage
            )
        if returncode == 0 and complete and stop_reason == "stop":
            return ParsedProviderResult(InvocationStatus.SUCCEEDED, output, session_id, usage=usage)
        raw_error = message.get("errorMessage")
        fallback = (
            f"pi exited with status {returncode}"
            if returncode != 0
            else f"pi stopped with reason {stop_reason}"
            if complete and stop_reason != "stop"
            else "pi stream ended without a completed assistant reply"
        )
        error = error_summary(
            raw_error if isinstance(raw_error, str) else stderr.decode(errors="replace"), fallback
        )
        lowered = error.lower()
        status = (
            InvocationStatus.BLOCKED
            if "no api key" in lowered or "/login" in lowered
            else failure_status(error)
        )
        return ParsedProviderResult(status, output, session_id, error, usage=usage)
