"""Cross-version extension contracts and live admission (ADR-0181)."""

from pathlib import Path

import pytest
from mcp.client import Client

from agentnave import mcp_runtime
from agentnave.extensions import EXTENSIONS, enabled_extensions
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.members import read_extension_settings


def test_history_only_when_extensions_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    scores = tmp_path / "scores"
    scores.mkdir()
    settings = tmp_path / "settings.json"
    assert not enabled_extensions()
    record = '{"score_id":"score-000000000001","status":"finished"}'
    (scores / "score-000000000001.checks.json").write_text(record)
    (scores / "score-000000000001.json").write_text(record)
    assert not enabled_extensions()
    (tmp_path / "decision-keys.json").write_text('{"version":1,"keys":{"gemini":"fake"}}')
    assert enabled_extensions() == EXTENSIONS
    assert not settings.exists()
    settings.write_text('{"version":1}')
    assert enabled_extensions() == EXTENSIONS
    settings.write_text('{"version":1,"history_retention_days":45,"extensions":{"score":true}}')
    assert not enabled_extensions()
    for case in ("isolated", "malformed"):
        settings.write_bytes(
            (
                Path(__file__).parent / f"fixtures/app-files/settings/valid-extensions-{case}.json"
            ).read_bytes()
        )
        assert not enabled_extensions()
        if case == "isolated":
            assert (read_extension_settings() or {})["future"] == {"mode": "x"}


@pytest.mark.asyncio
async def test_session_projection_and_live_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    path = tmp_path / "settings.json"
    path.write_text('{"version":1,"extensions":{"score":true}}')
    async with Client(mcp) as client:
        before = (await client.list_tools(cache_mode="refresh")).tools
        assert {t.name for t in before} >= EXTENSIONS
        path.write_text('{"version":1,"extensions":{}}')
        assert (await client.list_tools(cache_mode="refresh")).tools == before
        result = await client.call_tool("score", {})
        assert result.is_error and "Settings" in str(result.content)
    async with Client(mcp) as client:
        after = (await client.list_tools()).tools
        assert not EXTENSIONS.intersection(t.name for t in after)
