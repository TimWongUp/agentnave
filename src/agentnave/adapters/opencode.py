"""Built-in OpenCode CLI adapter over standard ACP (`opencode acp`, ADR-0182)."""

from __future__ import annotations

from collections.abc import Mapping

from agentnave.acp_profiles import DEFAULT_RESUME_METHOD
from agentnave.adapters.acp import AcpBaseAdapter
from agentnave.models import InvocationRequest


class OpenCodeAdapter(AcpBaseAdapter):
    name = "opencode"
    executable_name = "opencode"
    persona_filename: str | None = "AGENTS.md"
    options_description = "permission_mode (ask, allow_all, deny_all)"

    def _acp_command(
        self, request: InvocationRequest
    ) -> tuple[tuple[str, ...], Mapping[str, str], str]:
        return (self.executable_path(), "acp"), {}, DEFAULT_RESUME_METHOD
