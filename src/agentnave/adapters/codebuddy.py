"""Transparent CodeBuddy Code CLI adapter."""

import json
import os
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from agentnave.adapters.base import (
    AdapterHooks,
    PreparedCommand,
    SteerAck,
    object_dict,
    option_args,
)
from agentnave.adapters.claude import ClaudeAdapter, print_command
from agentnave.models import InvocationRequest


class CodeBuddyAdapter(ClaudeAdapter):
    """Use CodeBuddy's documented Claude-compatible stream result contract."""

    name = "codebuddy"
    options_description = "permission_mode, agent, fallback_model"
    executable = "codebuddy"
    # Its own variables, none of Claude Code's.
    account_env: str | None = None
    account_home = ""
    host_session_env = ()
    retired_options = frozenset({"restricted_tools"})
    _options = {
        "model": "--model",
        "effort": "--effort",
        "permission_mode": "--permission-mode",
        "agent": "--agent",
        "fallback_model": "--fallback-model",
    }

    def quota_reset(self, stdout: bytes, stderr: bytes, now: datetime) -> datetime | None:
        return None

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]:
        return option_args(request, self._options)

    def fast_refusal(
        self, model: str, cwd: Path, published: Collection[str], account_dir: str | None
    ) -> str | None:
        return AdapterHooks.fast_refusal(self, model, cwd, published, account_dir)

    def can_answer_questions(self, request: InvocationRequest) -> bool:
        return False

    def supports_steer(self, request: InvocationRequest) -> bool:
        return True

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes:
        # The CLI checks the turn itself and answers "stale"; turn_seq does not go in the frame.
        frame = {
            "type": "control_request",
            "request_id": steer_id,
            "request": {
                "subtype": "steer",
                "content_blocks": [{"type": "text", "text": message}],
                "client_user_message_id": steer_id,
            },
        }
        return json.dumps(frame, ensure_ascii=False).encode() + b"\n"

    def steer_ack_event(self, event: dict[str, object]) -> SteerAck | None:
        """`steered:true` was queued for the running turn; `steered:false` (idle, stale) and
        an error response are answered before the text reaches the CLI's buffer."""
        if event.get("type") != "control_response":
            return None
        response = object_dict(event.get("response"))
        steer_id = response.get("request_id")
        if not isinstance(steer_id, str):
            return None
        if response.get("subtype") == "error":
            error = response.get("error")
            return SteerAck(steer_id, "rejected", error if isinstance(error, str) else "error")
        result = object_dict(response.get("response"))
        session = result.get("session_id")
        if result.get("steered") is True:
            return SteerAck(
                steer_id, "accepted", provider_ref=session if isinstance(session, str) else None
            )
        reason = result.get("reason")
        return SteerAck(steer_id, "rejected", reason if isinstance(reason, str) else "not steered")

    def terminal_event(self, event: dict[str, object]) -> bool:
        # In stream-json input mode the CLI waits for more input after its result; the service
        # stops it once the grace period passes.
        return event.get("type") == "result"

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        prepared = print_command(self, request)
        # One user frame on stdin, which stays open for steer control frames.
        frame = {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": request.prompt}]},
        }
        prepared = replace(
            prepared,
            argv=(*prepared.argv[:2], "--input-format", "stream-json", *prepared.argv[2:]),
            stdin=json.dumps(frame, ensure_ascii=False).encode() + b"\n",
            keep_stdin_open=True,
        )
        if os.environ.get("CODEBUDDY_HOST") != "workbuddy-desktop":
            return prepared
        # The desktop's product selects account-scoped login, which the standalone
        # CLI cannot restore. Let it load its own product and existing CLI login.
        return replace(
            prepared,
            unset_env=(
                *prepared.unset_env,
                "ACC_PRODUCT_CONFIG",
                "ACC_PRODUCT_CONFIG_V2",
                "ACC_PRODUCT_CONFIG_V3",
                "ACC_PRODUCT_CONFIG_PATH",
            ),
        )
