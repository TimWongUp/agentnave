"""Dispatch cards on Antigravity (ADR-0140): conditional definitions and the card read."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from fake_cli import write_fake_cli
from mcp import Client
from mcp.client.extension import advertise
from mcp_types import CallToolResult

from agentnave import dispatch_card, mcp_runtime
from agentnave.adapters.base import AdapterHooks
from agentnave.core import TASK_SEPARATOR
from agentnave.host import Host
from agentnave.mcp_server import mcp

UI = dispatch_card.EXTENSION_ID
BOSS = "boss-a"


def _installed(_adapter: AdapterHooks) -> bool:
    return True


@pytest.fixture(autouse=True)
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A Claude CLI that answers once the file named on its WAIT: line exists."""
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("antigravity", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, os, sys, time\n"
        f"prompt = sys.stdin.read().split({TASK_SEPARATOR!r}, 1)[1]\n"
        "flag = next((l[5:].strip() for l in prompt.splitlines() if l.startswith('WAIT:')), '')\n"
        "while flag and not os.path.exists(flag):\n"
        "    time.sleep(0.05)\n"
        "print(json.dumps({'type': 'result', 'result': '**登录已修好**\\n补了两条测试', "
        "'session_id': f'sess-{os.getpid()}', 'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    yield


@asynccontextmanager
async def _client(*, ui: bool = True) -> AsyncGenerator[Client]:
    extensions = [advertise(UI, {"mimeTypes": [dispatch_card.MIME_TYPE]})] if ui else None
    async with Client(mcp, extensions=extensions) as client:
        yield client


def _data(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    return cast(dict[str, Any], result.structured_content)


async def _until(check: Callable[[], Awaitable[dict[str, Any] | None]]) -> dict[str, Any]:
    for _ in range(200):
        if (found := await check()) is not None:
            return found
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


async def _definitions(client: Client) -> list[dict[str, Any]]:
    tools = (await client.list_tools(cache_mode="refresh")).tools
    return [tool.model_dump(by_alias=True, mode="json", exclude_none=True) for tool in tools]


def _no_t3(_host: object) -> str:
    return "none"


def _t3_main(_host: object) -> str:
    return "main"


@pytest.mark.asyncio
async def test_cards_only_for_tested_hosts_that_declared_the_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mcp_runtime, "current_t3_mode", _no_t3)
    async with _client(ui=False) as client:
        plain = await _definitions(client)
        refused = await client.call_tool(dispatch_card.STATE_TOOL, {"tasks": []})
        resources = (await client.list_resources()).resources
    assert all("_meta" not in tool for tool in plain)
    assert dispatch_card.STATE_TOOL not in {tool["name"] for tool in plain}
    assert refused.is_error
    assert resources == []

    async with _client() as client:
        carded = await _definitions(client)
        resources = (await client.list_resources()).resources
        page = (await client.read_resource(dispatch_card.CARD_URI)).contents[0]
        older = (await client.read_resource(f"{dispatch_card.URI_PREFIX}0123456789ab")).contents
    by_name = {tool["name"]: tool for tool in carded}
    uri = dispatch_card.card_uri(mcp_runtime.HOST)
    for name in dispatch_card.CARD_TOOLS & set(by_name):
        assert by_name[name]["_meta"] == {"ui": {"resourceUri": uri}, "ui/resourceUri": uri}
    assert {"start_agent", "run_round"} <= set(by_name)
    state = by_name.pop(dispatch_card.STATE_TOOL)
    assert state["_meta"] == {"ui": {"resourceUri": uri, "visibility": ["app"]}}
    assert state["annotations"]["readOnlyHint"] is True
    # Apart from the card _meta, every definition is the plain one.
    for tool in by_name.values():
        tool.pop("_meta", None)
    assert list(by_name.values()) == plain

    assert uri == dispatch_card.CARD_URI
    assert [(str(item.uri), item.mime_type) for item in resources] == [
        (uri, dispatch_card.MIME_TYPE)
    ]
    assert page.mime_type == dispatch_card.MIME_TYPE
    text = getattr(page, "text", "")
    assert text == dispatch_card.card_html() and "data:image/svg+xml;base64," in text
    assert "/*__" not in text and "<script src" not in text
    assert getattr(older[0], "text", "") == text  # a card saved by an older version still loads

    # Codex desktop caches pages by address: its card and state tool follow the page version.
    # WorkBuddy keeps the fixed address, as Antigravity does.
    for host, expected in (
        (Host("codex", "env"), dispatch_card.URI_PREFIX),
        (Host("workbuddy", "env"), dispatch_card.CARD_URI),
    ):
        monkeypatch.setattr(mcp_runtime, "HOST", host)
        async with _client() as client:
            tools = {tool["name"]: tool for tool in await _definitions(client)}
            listed = [str(item.uri) for item in (await client.list_resources()).resources]
        card = tools["start_agent"]["_meta"]["ui"]["resourceUri"]
        assert tools[dispatch_card.STATE_TOOL]["_meta"]["ui"]["resourceUri"] == card
        assert listed == [card] and dispatch_card.is_card_uri(card)
        if host.name == "codex":
            assert card.startswith(expected) and len(card) == len(expected) + 12
        else:
            assert card == expected

    # Another host, or a tested host inside T3, gets the plain definitions.
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    async with _client() as client:
        assert all("_meta" not in tool for tool in await _definitions(client))
        assert (await client.call_tool(dispatch_card.STATE_TOOL, {"tasks": []})).is_error
    monkeypatch.setattr(mcp_runtime, "HOST", Host("antigravity", "env"))
    monkeypatch.setattr(mcp_runtime, "current_t3_mode", _t3_main)
    async with _client() as client:
        names = {tool["name"]: tool for tool in await _definitions(client)}
        assert dispatch_card.STATE_TOOL not in names
        assert all("_meta" not in tool for tool in names.values())


@pytest.mark.asyncio
async def test_work_card_reads_running_ended_foreign_and_restarted_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_runtime, "current_t3_mode", _no_t3)
    flag = tmp_path / "done"
    async with _client() as client:
        started = _data(
            await client.call_tool(
                "start_agent",
                {
                    "provider": "claude",
                    "provider_options": {"model": "claude-haiku-5-5", "effort": "high"},
                    "cwd": str(tmp_path),
                    "prompt": f"## 修复登录页\nWAIT:{flag}",
                    "manager_session_id": BOSS,
                },
            )
        )
        ref = {
            "invocation_id": started["invocation_id"],
            "conversation_id": started["conversation_id"],
        }

        async def read(session: str | None = BOSS, refs: list[Any] | None = None) -> dict[str, Any]:
            arguments: dict[str, Any] = {"tasks": refs or [ref]}
            if session is not None:
                arguments["manager_session_id"] = session
            return _data(await client.call_tool(dispatch_card.STATE_TOOL, arguments))

        running = await read()
        assert running["kind"] == "work" and running["done"] is False
        (member,) = running["members"]
        assert member["visible"] is True and member["status"] in ("queued", "running")
        assert member["provider"] == "claude" and member["character"] == "claude"
        assert member["name"] == "claude-haiku-5-5 · high · Claude Code"
        # The avatar mode is read from settings.json on every refresh.
        assert running["avatar"] == "logo"
        settings = tmp_path / "data" / "settings.json"
        settings.write_text('{"version": 1, "card_avatar": "character"}')
        assert (await read())["avatar"] == "character"
        settings.write_text('{"version": 1, "card_avatar": "photo"}')
        assert (await read())["avatar"] == "logo"
        settings.unlink()
        assert member["task"] == "修复登录页" and member["started"]

        # Another workspace, or an id never seen, reads as not visible without an error.
        foreign = await read("boss-b", [ref, {"invocation_id": "nope"}])
        assert [m["visible"] for m in foreign["members"]] == [False, False]
        assert foreign["visible"] is False and foreign["done"] is True
        # Without a boss chat ID, the workspaces this connection dispatched for are readable.
        assert (await read(None))["members"][0]["visible"] is True

        flag.touch()

        async def ended() -> dict[str, Any] | None:
            state = await read()
            return state if state["done"] else None

        finished = (await _until(ended))["members"][0]
        assert finished["status"] == "succeeded"
        assert finished["reply"] == "登录已修好 补了两条测试"
        assert finished["updated"] >= finished["started"][:19]

    # A new server reads the same card from saved history.
    async with _client() as client:
        restarted = _data(
            await client.call_tool(
                dispatch_card.STATE_TOOL, {"tasks": [ref], "manager_session_id": BOSS}
            )
        )
        assert restarted["done"] is True
        assert restarted["members"][0]["status"] == "succeeded"
        foreign = _data(
            await client.call_tool(
                dispatch_card.STATE_TOOL, {"tasks": [ref], "manager_session_id": "boss-b"}
            )
        )
        assert foreign["members"][0]["visible"] is False


@pytest.mark.asyncio
async def test_meeting_card_reads_topic_and_seats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_runtime, "current_t3_mode", _no_t3)
    flag = tmp_path / "seat"
    async with _client() as client:
        group = _data(
            await client.call_tool(
                "run_round",
                {
                    "title": "登录方案",
                    "cwd": str(tmp_path),
                    "members": [{"id": seat, "provider": "claude"} for seat in ("a", "b")],
                    "manager_session_id": BOSS,
                },
            )
        )
        round_ = _data(
            await client.call_tool(
                "run_round",
                {
                    "group_id": group["group_id"],
                    "seats": ["a", "b"],
                    "order": "parallel",
                    "prompt": f"要不要换 OAuth？\nWAIT:{flag}",
                    "manager_session_id": BOSS,
                },
            )
        )["round"]
        arguments = {
            "meeting_id": round_["group_id"],
            "round": round_["round"],
            "manager_session_id": BOSS,
        }
        running = _data(await client.call_tool(dispatch_card.STATE_TOOL, arguments))
        assert running["kind"] == "meeting" and running["title"] == "登录方案"
        assert running["round"] == 1 and running["done"] is False
        assert running["topic"].startswith("要不要换 OAuth？")
        assert [m["ref"] for m in running["members"]] == ["a", "b"]
        assert all(m["status"] in ("queued", "running") for m in running["members"])
        # No model recorded and no effort: the unknown placeholder and the CLI only.
        assert running["members"][0]["name"] == "未记录模型 · Claude Code"
        assert running["members"][0]["character"] == "default"

        flag.touch()

        async def ended() -> dict[str, Any] | None:
            state = _data(await client.call_tool(dispatch_card.STATE_TOOL, arguments))
            return state if state["done"] else None

        finished = await _until(ended)
        assert {m["status"] for m in finished["members"]} == {"succeeded"}
        assert finished["members"][0]["reply"] == "登录已修好 补了两条测试"

        hidden = _data(
            await client.call_tool(
                dispatch_card.STATE_TOOL, {**arguments, "manager_session_id": "boss-b"}
            )
        )
        assert hidden == {
            "kind": "meeting",
            "avatar": "logo",
            "visible": False,
            "done": True,
            "members": [],
        }
