"""Provider text cut inside an emoji (a lone surrogate) must not lose the rest of the result."""

from __future__ import annotations

import io
import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fake_cli import write_fake_cli
from mcp import Client
from mcp_types import CallToolResult

from agentnave import agy_acp, mcp_bridge, mcp_runtime, pi_rpc
from agentnave.adapters import codex_app_server, zcode_protocol
from agentnave.adapters.base import AdapterHooks
from agentnave.claude_tui import hooks, turn
from agentnave.host import Host
from agentnave.json_text import json_text
from agentnave.mcp_server import mcp
from agentnave.native_sessions import parse_json_object


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (r"cut \ud83d end", "cut \ufffd end"),
        (r"\ude00 low first", "\ufffd low first"),
        (r"at the end \uD83D", "at the end \ufffd"),
        (r"whole \ud83d\ude00", "whole \U0001f600"),
        (r"literal \\ud83d 中文", r"literal \ud83d 中文"),
    ],
)
def test_provider_json_keeps_everything_but_the_lone_half(raw: str, text: str) -> None:
    event = parse_json_object(f'{{"n": [{{"t": "{raw}"}}], "big": {"9" * 5000}, "x": 1.5}}')
    assert event == {"n": [{"t": text}], "big": "9" * 5000, "x": 1.5}


def test_an_emoji_split_over_two_joined_parts_is_whole_again() -> None:
    assert json.loads(json_text({"t": "a\ud83d" + "\ude00b"})) == {"t": "a\U0001f600b"}
    assert json_text({"t": "中文 😀"}) == '{"t": "中文 😀"}'  # CJK stays unescaped


@pytest.mark.parametrize(
    "emit",
    [
        agy_acp.emit,
        pi_rpc.emit,
        turn.emit,
        zcode_protocol.emit,
        codex_app_server.emit,
        mcp_bridge._write_stdout,  # pyright: ignore[reportPrivateUsage]
    ],
    ids=["agy", "pi", "claude", "zcode", "codex", "mcp-bridge"],
)
def test_helpers_still_write_an_event_with_a_lone_half(
    emit: Callable[[dict[str, Any]], object], monkeypatch: pytest.MonkeyPatch
) -> None:
    buffer = io.BytesIO()
    monkeypatch.setattr("sys.stdout", SimpleNamespace(buffer=buffer))
    emit({"result": "中文 \ud83d end"})
    assert json.loads(buffer.getvalue().decode("utf-8")) == {"result": "中文 \ufffd end"}


def test_the_claude_hook_still_hands_over_an_event_with_a_lone_half(tmp_path: Path) -> None:
    path = tmp_path / "event.json"
    hooks.atomic_json(path, {"last_assistant_message": "中文 \ud83d end"})
    event = json.loads(path.read_text(encoding="utf-8"))
    assert event == {"last_assistant_message": "中文 \ud83d end"}


@pytest.mark.asyncio
async def test_a_result_cut_inside_an_emoji_is_saved_and_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def installed(_adapter: AdapterHooks) -> bool:
        return True

    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", installed)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, sys\n"
        "sys.stdin.read()\n"
        "print(json.dumps({'type': 'result', 'result': '结论 \\ud83d 完整', 'session_id': 's-1', "
        "'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def data(result: CallToolResult) -> dict[str, Any]:
        assert not result.is_error, result.content
        return cast(dict[str, Any], result.structured_content)

    async with Client(mcp) as client:
        task = {"role": "check", "provider": "claude", "prompt": "hi"}
        started = data(
            await client.call_tool("start_agent", {"tasks": [task], "cwd": str(tmp_path)})
        )
        [update] = data(await client.call_tool("wait", {}))["updates"]
        assert update["status"] == "succeeded" and update["output"] == "结论 \ufffd 完整"
        history = data(
            await client.call_tool(
                "read_conversation", {"conversation_id": started["conversation_id"]}
            )
        )
        assert history["tasks"][0]["status"] == "succeeded"
