"""Cross-version extension contracts and live admission (ADR-0181)."""

import json
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.client import Client

from agentnave import mcp_runtime
from agentnave.extensions import EXTENSION_TOOLS, enabled_extensions
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.members import read_extension_settings

FIXTURES = Path(__file__).parent / "fixtures/app-files"
CASES = cast(
    list[dict[str, Any]], json.loads((FIXTURES.parent / "extensions/cases.json").read_bytes())
)


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_shared_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: dict[str, Any]
) -> None:
    """The tray's `settings/extensions.rs` reads the same cases."""
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    for name, content in case["files"].items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content)
        path.write_text(text, encoding="utf-8")
    try:
        for name, target in case.get("links", {}).items():
            (tmp_path / name).symlink_to(tmp_path / target)
    except OSError:
        pytest.skip("symlinks are unavailable")
    before = sorted(tmp_path.rglob("*"))
    assert sorted(enabled_extensions()) == case["enabled"]
    assert enabled_extensions(tmp_path) == enabled_extensions()
    assert sorted(tmp_path.rglob("*")) == before


def test_invalid_settings_turn_every_extension_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    settings = tmp_path / "settings.json"
    (tmp_path / "voice.json").write_text('{"enabled":true}')
    assert enabled_extensions() == {"voice"}
    settings.write_text('{"version":1,"history_retention_days":45,"extensions":{"score":true}}')
    assert not enabled_extensions()
    settings.write_bytes((FIXTURES / "settings/valid-extensions-isolated.json").read_bytes())
    section = cast(dict[str, object], read_extension_settings()["extensions"])
    assert section["future"] == {"mode": "x"}


@pytest.mark.asyncio
async def test_session_projection_and_live_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    path = tmp_path / "settings.json"
    path.write_text('{"version":1,"extensions":{"score":true,"specialists":true}}')
    bot = {"id": "alpha", "description": "d", "provider": "claude", "account": "a", "model": "m"}
    (tmp_path / "bots.json").write_text(json.dumps({"version": 1, "bots": [bot]}))
    async with Client(mcp) as client:
        before = (await client.list_tools(cache_mode="refresh")).tools
        assert {t.name for t in before} >= set(EXTENSION_TOOLS)
        path.write_text('{"version":1,"extensions":{"score":false,"specialists":false}}')
        assert (await client.list_tools(cache_mode="refresh")).tools == before
        for name in EXTENSION_TOOLS:
            result = await client.call_tool(name, {})
            assert result.is_error and "Settings" in str(result.content)
        named = {"prompt": "p", "role": "r", "bot": "alpha"}
        result = await client.call_tool("start_agent", {"tasks": [named], "cwd": str(tmp_path)})
        assert result.is_error and "Specialists" in str(result.content)
        members = (await client.call_tool("list_members", {})).structured_content
        assert members is not None and "alpha" not in json.dumps(members)
    async with Client(mcp) as client:
        after = (await client.list_tools()).tools
        assert not set(EXTENSION_TOOLS).intersection(t.name for t in after)


@pytest.mark.asyncio
async def test_t3_child_refusal_comes_before_the_extension_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.t3 import reset_t3_mode_cache

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:abc")

    def _no_second_claude(*_args: object) -> bool:
        return False

    monkeypatch.setattr("agentnave.t3._has_second_claude_ancestor", _no_second_claude)
    reset_t3_mode_cache()
    async with Client(mcp) as client:
        for name in EXTENSION_TOOLS:
            result = await client.call_tool(name, {})
            assert result.is_error and "child thread" in str(result.content).lower()
            assert "Extensions" not in str(result.content)
    reset_t3_mode_cache()
