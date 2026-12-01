"""How the MCP server publishes dispatch cards; mcp_runtime._Server calls these (ADR-0140)."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.mcpserver.context import Context
from mcp_types import ClientCapabilities, Resource, Tool

from agentnave.dispatch_card import (
    CARD_TOOLS,
    MIME_TYPE,
    STATE_TOOL,
    card_html,
    card_tool_meta,
    card_uri,
    resource_meta,
    state_tool_meta,
)
from agentnave.models import Host


def context_capabilities(context: Context[Any, Any] | None) -> ClientCapabilities | None:
    """The calling client's capabilities; None for a direct call outside a request."""
    try:
        return context.client_capabilities if context is not None else None
    except (LookupError, ValueError, AttributeError):
        return None


def _with_meta(tool: Tool, meta: dict[str, Any]) -> Tool:
    return tool.model_copy(update={"meta": {**(tool.meta or {}), **meta}})


def carded_tools(host: Host, published: list[Tool], registered: list[Tool]) -> list[Tool]:
    """The published tools with the card on dispatch tools, plus the app-only state tool."""
    carded = [
        _with_meta(tool, card_tool_meta(host)) if tool.name in CARD_TOOLS else tool
        for tool in published
    ]
    state = next(tool for tool in registered if tool.name == STATE_TOOL)
    schema = json.loads(json.dumps(state.input_schema))
    schema["additionalProperties"] = False
    carded.append(
        _with_meta(state.model_copy(update={"input_schema": schema}), state_tool_meta(host))
    )
    return carded


def card_resource(host: Host) -> Resource:
    return Resource(
        uri=card_uri(host),
        name="dispatch-card",
        title="AgentNave dispatch card",
        mime_type=MIME_TYPE,
        _meta=resource_meta(),
    )


def card_contents() -> list[ReadResourceContents]:
    return [ReadResourceContents(content=card_html(), mime_type=MIME_TYPE, meta=resource_meta())]


def remember_workspace(runtime: Any, arguments: dict[str, Any]) -> None:
    """Note the workspace a carded dispatch worked for, so its card may read it."""
    session = arguments.get("manager_session_id")
    workspace = runtime.conversations.inbox_key(session if isinstance(session, str) else None)
    runtime.card_workspaces.add(workspace)
