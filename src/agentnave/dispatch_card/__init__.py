"""Dispatch cards: an MCP Apps (`io.modelcontextprotocol/ui`) page on dispatch tools (ADR-0140).

start_agent and start_agents carry a work card, run_round a meeting card; the card reads its
employees through the app-only `dispatch_card_state` tool. Only an Antigravity boss that
declared the extension sees any of it; every other connection gets unchanged definitions.
"""

from __future__ import annotations

import base64
import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any

from mcp_types import ClientCapabilities

from agentnave.models import Host

EXTENSION_ID = "io.modelcontextprotocol/ui"
MIME_TYPE = "text/html;profile=mcp-app"
CARD_TOOLS = frozenset({"start_agent", "start_agents", "run_round"})
STATE_TOOL = "dispatch_card_state"
URI_PREFIX = "ui://agentnave/dispatch-card/"

_DIR = Path(__file__).parent


def cards_enabled(host: Host, t3_mode: str, capabilities: ClientCapabilities | None) -> bool:
    """Antigravity outside T3, whose client declared MCP Apps with the card's MIME type."""
    if host.name != "antigravity" or t3_mode != "none" or capabilities is None:
        return False
    settings = (capabilities.extensions or {}).get(EXTENSION_ID)
    if not isinstance(settings, dict):
        return False
    mime_types: Any = settings.get("mimeTypes")  # pyright: ignore[reportUnknownMemberType]
    return isinstance(mime_types, list) and MIME_TYPE in mime_types


@cache
def card_html() -> str:
    """The single-file card page with the CLI logos inlined as data URIs."""
    logos = {
        path.stem: "data:image/svg+xml;base64," + base64.b64encode(path.read_bytes()).decode()
        for path in sorted((_DIR / "logos").glob("*.svg"))
    }
    page = (_DIR / "card.html").read_text(encoding="utf-8")
    return page.replace("/*__LOGOS__*/{}", json.dumps(logos, separators=(",", ":")))


@cache
def card_uri() -> str:
    """Changes with the page, so hosts that cache by URI load the new one."""
    digest = hashlib.sha256(card_html().encode()).hexdigest()[:12]
    return f"{URI_PREFIX}{digest}"


def is_card_uri(uri: str) -> bool:
    """Any card version: a card saved in an older chat loads the current page."""
    return uri.startswith(URI_PREFIX)


def card_tool_meta() -> dict[str, Any]:
    uri = card_uri()
    return {"ui": {"resourceUri": uri}, "ui/resourceUri": uri}


def state_tool_meta() -> dict[str, Any]:
    return {"ui": {"resourceUri": card_uri(), "visibility": ["app"]}}


def resource_meta() -> dict[str, Any]:
    return {"ui": {"prefersBorder": True}}
