"""Headless cold-start tests: read-only PATH fallback when members.json is absent."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import pytest
from fake_cli import write_fake_cli
from mcp import Client

from agentnave import mcp_runtime
from agentnave.adapters.base import AdapterHooks
from agentnave.host import Host
from agentnave.mcp_server import mcp


def _payload(content: Any) -> dict[str, Any]:
    assert isinstance(content, dict)
    return cast(dict[str, Any], content)


def _install_fake_claude(bin_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Install a fast fake `claude` executable that asserts cold-start defaults."""
    claude_code = (
        "import json, sys\n"
        "prompt = sys.stdin.buffer.read().decode()\n"
        "assert '--model' not in sys.argv, f'unexpected --model: {sys.argv}'\n"
        "assert 'bypassPermissions' in ' '.join(sys.argv), f'missing full tier: {sys.argv}'\n"
        "print(json.dumps({'type':'system','subtype':'init','session_id':'claude-cold-1'}), flush=True)\n"
        "print(json.dumps({'type':'result','subtype':'success','result':'claude-ok:' + prompt[:20]}), flush=True)\n"
    )
    write_fake_cli(bin_dir, "claude", claude_code)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.mark.asyncio
async def test_cold_start_list_members_path_fallback_and_zero_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "empty-data-root"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.delenv("AGENTNAVE_HOST", raising=False)
    monkeypatch.delenv("AGENTNAVE_EXCLUDED_PROVIDERS", raising=False)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude", "grok"}))

    installed_set = {"claude", "codex", "grok", "opencode"}

    def fake_installed(adapter: AdapterHooks) -> bool:
        return adapter.name in installed_set

    monkeypatch.setattr(AdapterHooks, "is_installed", fake_installed)

    async with Client(mcp) as client:
        # 1. Overview includes compact discovery metadata when configured=False.
        overview = _payload((await client.call_tool("list_members", {})).structured_content)
        assert overview["configured"] is False
        assert overview["discovery"] == {
            "source": "path_fallback",
            "detected": ["claude", "codex", "grok", "opencode"],
            "login_verified": False,
            "note": (
                "Read-only PATH detection (no members.json written); CLI login is not verified. "
                "Configure defaults in the AgentNave App or via agn-setup."
            ),
        }
        # Task providers respect host exclusion (claude) and AGENTNAVE_EXCLUDED_PROVIDERS (grok).
        assert "codex" in overview["providers"]["task"]
        assert "opencode" in overview["providers"]["task"]
        assert "claude" not in overview["providers"]["task"]
        assert "grok" not in overview["providers"]["task"]
        # Discussion providers include all detected CLIs.
        assert set(overview["providers"]["discussion"]) == installed_set
        assert "acp" not in overview["discovery"]["detected"]

        # 2. Single-provider view marks login_verified=False only for installed CLIs.
        codex_detail = _payload(
            (await client.call_tool("list_members", {"provider": "codex"})).structured_content
        )
        assert codex_detail["configured"] is False
        assert codex_detail["login_verified"] is False
        assert "installed" not in codex_detail

        pi_detail = _payload(
            (await client.call_tool("list_members", {"provider": "pi"})).structured_content
        )
        assert pi_detail["configured"] is False
        assert pi_detail["installed"] is False
        assert "login_verified" not in pi_detail

        # 3. provider="all" marks login_verified=False only on installed entries.
        all_detail = _payload(
            (await client.call_tool("list_members", {"provider": "all"})).structured_content
        )
        assert all_detail["configured"] is False
        providers_map = cast(dict[str, dict[str, Any]], all_detail["providers"])
        assert providers_map["opencode"]["login_verified"] is False
        assert providers_map["codex"]["login_verified"] is False
        assert "login_verified" not in providers_map["pi"]
        assert providers_map["pi"]["installed"] is False
        assert "login_verified" not in providers_map["acp"]

    # Read-only guarantee: no members.json or config files created.
    assert not (data_dir / "members.json").exists()
    assert not (data_dir / "orchestration.json").exists()


@pytest.mark.asyncio
async def test_configured_members_omits_discovery_and_login_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "configured-data"
    data_dir.mkdir()
    (data_dir / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {"codex": {"models": {}}},
                "modes": {"task": {"codex": {"models": []}}},
            }
        ),
        encoding="utf-8",
    )

    def _always_installed(_adapter: AdapterHooks) -> bool:
        return True

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", _always_installed)

    async with Client(mcp) as client:
        overview = _payload((await client.call_tool("list_members", {})).structured_content)
        assert overview["configured"] is True
        assert "discovery" not in overview

        codex_detail = _payload(
            (await client.call_tool("list_members", {"provider": "codex"})).structured_content
        )
        assert codex_detail["configured"] is True
        assert "login_verified" not in codex_detail

        all_detail = _payload(
            (await client.call_tool("list_members", {"provider": "all"})).structured_content
        )
        assert all_detail["configured"] is True
        for entry in cast(dict[str, dict[str, Any]], all_detail["providers"]).values():
            assert "login_verified" not in entry


@pytest.mark.asyncio
async def test_corrupt_members_json_fails_without_path_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "corrupt-data"
    data_dir.mkdir()
    (data_dir / "members.json").write_text("{not valid json", encoding="utf-8")

    def _always_installed(_adapter: AdapterHooks) -> bool:
        return True

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", _always_installed)

    async with Client(mcp) as client:
        result = await client.call_tool("list_members", {})
        assert result.is_error is True
        assert "members.json" in str(result.content)


@pytest.mark.asyncio
async def test_cold_start_core_flows_start_agent_run_round_and_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "cold-flows-data"
    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _install_fake_claude(bin_dir, monkeypatch)

    def _claude_installed(adapter: AdapterHooks) -> bool:
        return adapter.name in {"claude", "grok"}

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("hermes", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"grok"}))
    monkeypatch.setattr(AdapterHooks, "is_installed", _claude_installed)

    session_id = "cold-start-boss-1"

    async with Client(mcp) as client:
        # 1. start_agent with explicit excluded provider is rejected.
        excluded = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"provider": "grok", "role": "smoke check", "prompt": "hi"}],
                "cwd": str(work_dir),
                "manager_session_id": session_id,
            },
        )
        assert excluded.is_error is True
        assert "excluded" in str(excluded.content).lower()

        # 2. start_agent with explicit installed provider succeeds without members.json.
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"provider": "claude", "role": "smoke check", "prompt": "ping"}],
                "cwd": str(work_dir),
                "manager_session_id": session_id,
                "wait": True,
            },
        )
        assert not started.is_error, started.content
        started_data = _payload(started.structured_content)
        assert started_data["provider"] == "claude"
        inv_id = started_data["invocation_id"]
        if started_data["status"] == "running":
            waited = _payload(
                (
                    await client.call_tool(
                        "wait", {"ids": [inv_id], "wait_seconds": 270, "include_output": True}
                    )
                ).structured_content
            )
            assert waited["all_finished"] is True
            assert waited["updates"][0]["status"] == "succeeded"
        else:
            assert started_data["status"] == "succeeded"

        # 3. run_round omitting members/seats without orchestration.json gives actionable guidance.
        no_seats = await client.call_tool(
            "run_round",
            {
                "title": "Cold start meeting",
                "cwd": str(work_dir),
                "prompt": "Discuss",
                "manager_session_id": session_id,
            },
        )
        assert no_seats.is_error is True
        err_text = str(no_seats.content)
        assert "list_members().providers.discussion" in err_text
        assert "agn-setup" in err_text

        # 4. run_round with explicit members and seats succeeds.
        meeting = await client.call_tool(
            "run_round",
            {
                "title": "Explicit cold meeting",
                "cwd": str(work_dir),
                "members": [
                    {"id": "claude-1", "provider": "claude"},
                    {"id": "claude-2", "provider": "claude"},
                ],
                "seats": ["claude-1", "claude-2"],
                "prompt": "Share a quick thought",
                "manager_session_id": session_id,
                "wait": True,
            },
        )
        assert not meeting.is_error, meeting.content
        meeting_data = _payload(meeting.structured_content)
        round_id = meeting_data["round"]["round_id"]
        if meeting_data["round"]["status"] == "running":
            waited_round = _payload(
                (
                    await client.call_tool(
                        "wait", {"ids": [round_id], "wait_seconds": 270, "include_output": True}
                    )
                ).structured_content
            )
            assert waited_round["all_finished"] is True
            assert waited_round["rounds"][0]["status"] == "finished"

        # 5. handoff query, release, and claim/withdraw work without members.json.
        initial_handoff = _payload((await client.call_tool("handoff", {})).structured_content)
        assert initial_handoff["waiting"] == []

        released = _payload(
            (
                await client.call_tool(
                    "handoff",
                    {
                        "release": True,
                        "note": "Cold-start handoff note",
                        "manager_session_id": session_id,
                    },
                )
            ).structured_content
        )
        assert released["status"] == "waiting"
        ws_id = released["workspace_id"]

        waiting = _payload((await client.call_tool("handoff", {})).structured_content)
        assert any(item["workspace_id"] == ws_id for item in waiting["waiting"])

        claimed = _payload(
            (
                await client.call_tool(
                    "handoff",
                    {"workspace_id": ws_id, "manager_session_id": "cold-start-boss-2"},
                )
            ).structured_content
        )
        assert claimed["status"] == "claimed"
        assert claimed["note"] == "Cold-start handoff note"

    # Still no members.json or orchestration.json written by the server.
    assert not (data_dir / "members.json").exists()
    assert not (data_dir / "orchestration.json").exists()
