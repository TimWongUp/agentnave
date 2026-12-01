"""Dispatch cards: an MCP Apps (`io.modelcontextprotocol/ui`) page on dispatch tools (ADR-0140).

start_agent and start_agents carry a work card, run_round a meeting card; the card reads its
employees through the app-only `dispatch_card_state` tool. Only an Antigravity boss that
declared the extension sees any of it; every other connection gets unchanged definitions.
"""

from __future__ import annotations

import base64
import json
from functools import cache
from pathlib import Path
from typing import Any

from mcp_types import ClientCapabilities

from agentnave.models import Host
from agentnave.naming import model_family

EXTENSION_ID = "io.modelcontextprotocol/ui"
MIME_TYPE = "text/html;profile=mcp-app"
CARD_TOOLS = frozenset({"start_agent", "start_agents", "run_round"})
STATE_TOOL = "dispatch_card_state"
URI_PREFIX = "ui://agentnave/dispatch-card/"
CARD_URI = "ui://agentnave/dispatch-card"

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


def _inlined(folder: str, pattern: str, mime: str) -> str:
    images = {
        path.stem: f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()
        for path in sorted((_DIR / folder).glob(pattern))
    }
    return json.dumps(images, separators=(",", ":"))


@cache
def card_html() -> str:
    """The single-file card page with the CLI logos and character heads as data URIs."""
    page = (_DIR / "card.html").read_text(encoding="utf-8")
    page = page.replace("/*__LOGOS__*/{}", _inlined("logos", "*.svg", "image/svg+xml"))
    return page.replace("/*__CHARACTERS__*/{}", _inlined("characters", "*.webp", "image/webp"))


@cache
def _characters() -> frozenset[str]:
    return frozenset(path.stem for path in (_DIR / "characters").glob("*.webp"))


# Family keys whose built-in character has another name (the tray's FAMILY_ART).
_ART = {"gpt": "codex"}


def character(provider: str, model: str | None) -> str:
    """The built-in head for a model, as the tray's art.character picks it; default otherwise."""
    family = model_family(model) or ("deepseek" if provider == "deepseek" else None)
    art = _ART.get(family or "", family)
    return art if art is not None and art in _characters() else "default"


def card_uri() -> str:
    """Fixed (ADR-0140): Antigravity lets a card call only the tools listed under its own
    address, so a new address would leave every card already in a chat unable to refresh."""
    return CARD_URI


def is_card_uri(uri: str) -> bool:
    """This address, or one a pre-release build gave with a version suffix."""
    return uri == CARD_URI or uri.startswith(URI_PREFIX)


def card_tool_meta() -> dict[str, Any]:
    uri = card_uri()
    return {"ui": {"resourceUri": uri}, "ui/resourceUri": uri}


def state_tool_meta() -> dict[str, Any]:
    return {"ui": {"resourceUri": card_uri(), "visibility": ["app"]}}


def resource_meta() -> dict[str, Any]:
    return {"ui": {"prefersBorder": True}}
