"""Transparent CodeBuddy Code CLI adapter."""

import os
from dataclasses import replace
from datetime import datetime

from agentnave.adapters.base import PreparedCommand, SteerAck, option_args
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

    def can_answer_questions(self, request: InvocationRequest) -> bool:
        return False

    def supports_steer(self, request: InvocationRequest) -> bool:
        return False

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes:
        raise ValueError("codebuddy does not support live steer")

    def steer_ack_event(self, event: dict[str, object]) -> SteerAck | None:
        return None

    def prepare(self, request: InvocationRequest) -> PreparedCommand:
        prepared = print_command(self, request)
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
