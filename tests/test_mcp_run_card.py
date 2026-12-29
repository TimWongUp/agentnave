"""Integration, security, agy runtime-model sync, and UI tests for MCP Apps run cards."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

import pytest
from fake_cli import fake_cli_launcher, write_fake_cli
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from agentnave import mcp_run_card, mcp_runtime, mcp_server
from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.adapters.base import AdapterHooks
from agentnave.adapters.claude import ClaudeAdapter
from agentnave.agy_acp.protocol import current_model, current_model_effort
from agentnave.conversations import Conversations
from agentnave.host import Host
from agentnave.mcp_run_card import (
    RUN_CARD_MIME_TYPE,
    RUN_CARD_RESOURCE_URI,
)
from agentnave.model_display import readable_model_name, split_model_and_effort
from agentnave.models import InvocationRequest
from agentnave.store import Record


def _as_dict(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return cast(dict[str, Any], value)


def _as_list(value: object) -> list[Any]:
    assert isinstance(value, list)
    return cast(list[Any], value)


def _write_fake_claude_cli(tmp_path: Path, body: str) -> Path:
    return fake_cli_launcher(write_fake_cli(tmp_path, "claude", body))


# 1. Official model name & Antigravity effort splitting tests


def test_split_model_and_effort_respects_official_mappings_and_avoids_arbitrary_names() -> None:
    assert split_model_and_effort("antigravity", "gemini-4-neon-medium", None) == (
        "gemini-4-neon",
        "medium",
    )
    assert split_model_and_effort("antigravity", "gemini-4-neon-high", None) == (
        "gemini-4-neon",
        "high",
    )
    assert split_model_and_effort("antigravity", "gemini-4-neon-xhigh", None) == (
        "gemini-4-neon",
        "xhigh",
    )
    assert split_model_and_effort("antigravity", "gemini-4-hydrogen-low", None) == (
        "gemini-4-hydrogen",
        "low",
    )
    assert split_model_and_effort("antigravity", "gemini-3.8-flash-high", None) == (
        "gemini-3.8-flash",
        "high",
    )
    assert split_model_and_effort("antigravity", "gemini-pro-orchestrator-neon", None) == (
        "gemini-pro-orchestrator-neon",
        None,
    )
    assert split_model_and_effort("antigravity", "claude-opus-4-6-thinking", None) == (
        "claude-opus-4-6-thinking",
        None,
    )
    # Arbitrary / unrecognized names must NOT be falsely split.
    assert split_model_and_effort("antigravity", "my-custom-low", None) == (
        "my-custom-low",
        None,
    )
    assert split_model_and_effort("antigravity", "foo-high", None) == ("foo-high", None)
    # Confirmed runtime effort strips redundant suffix cleanly even for non-official test slugs.
    assert split_model_and_effort("antigravity", "gemini-example-medium", "medium") == (
        "gemini-example",
        "medium",
    )
    # Non-Antigravity CLIs never strip suffixes from model names.
    assert split_model_and_effort("codebuddy", "glm-5.3-flash-max", None) == (
        "glm-5.3-flash-max",
        None,
    )
    assert split_model_and_effort("codex", "gpt-5.4", "xhigh") == ("gpt-5.4", "xhigh")

    assert readable_model_name("gemini-4-neon") == "Gemini 4 Neon"
    assert readable_model_name("claude-opus-4-6") == "Opus 4.6"
    assert readable_model_name("gpt-5.4") == "GPT-5.4"
    assert readable_model_name("my-custom-low") == "my-custom-low"


def test_agy_protocol_current_model_effort_distinguishes_leveled_and_unleveled_slugs() -> None:
    leveled = {
        "models": {
            "currentModelId": "gemini-4-neon-high",
            "availableModels": [{"modelId": "gemini-4-neon-high"}],
        },
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gemini-4-neon"},
            {"id": "thought_level", "category": "thought_level", "currentValue": "high"},
        ],
    }
    assert current_model_effort(leveled) == ("gemini-4-neon-high", "high")
    assert current_model(leveled) == "gemini-4-neon-high"

    unleveled = {
        "models": {
            "currentModelId": "gemini-4-neon-high",
            "availableModels": [
                {"modelId": "gemini-pro-orchestrator-neon"},
                {"modelId": "gemini-4-hydrogen-low"},
            ],
        },
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gemini-pro-orchestrator-neon"},
            {"id": "thought_level", "category": "thought_level", "currentValue": "high"},
        ],
    }
    assert current_model_effort(unleveled) == ("gemini-pro-orchestrator-neon", None)


# 2. Real STDIO / SDK resource discovery, reading, and host metadata compatibility


@pytest.mark.asyncio
async def test_stdio_discovers_reads_run_card_resource_and_codex_metadata(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    script = "from agentnave.mcp_server import main; main()"
    env = {
        "PATH": os.environ["PATH"],
        "AGENTNAVE_DATA_DIR": str(data_dir),
        "AGENTNAVE_HOST": "codex",
    }
    params = StdioServerParameters(command=sys.executable, args=["-P", "-c", script], env=env)
    async with Client(params) as client:
        resources = (await client.list_resources()).resources
        by_uri = {str(r.uri): r for r in resources}
        assert RUN_CARD_RESOURCE_URI in by_uri
        card_res = by_uri[RUN_CARD_RESOURCE_URI]
        assert card_res.mime_type == RUN_CARD_MIME_TYPE
        res_meta = _as_dict(card_res.meta)
        assert _as_dict(res_meta["ui"])["csp"] == {"connectDomains": [], "resourceDomains": []}

        read = await client.read_resource(RUN_CARD_RESOURCE_URI)
        assert len(read.contents) == 1
        content = read.contents[0]
        assert content.mime_type == RUN_CARD_MIME_TYPE
        html = getattr(content, "text", "")
        # Hosts cache by address: it must name the content actually served, and be the only one.
        digest = hashlib.sha256(html.encode("utf-8")).hexdigest()[:8]
        assert [uri for uri in by_uri if "run-card" in uri] == [f"ui://agn/run-card-{digest}.html"]
        assert "<!DOCTYPE html>" in html
        assert "ui/initialize" in html
        assert "ui/notifications/tool-result" in html
        assert "run_card_state" in html
        # Must not contain prototype simulation controls, fake data, or local absolute paths.
        for forbidden in (
            "demo-dock",
            "模拟演示",
            "WORKER_START",
            "验证登录修复",
            "旧版 Safari",
            "/Users/",
            "../gemini",
        ):
            assert forbidden not in html, f"Forbidden prototype artifact found: {forbidden}"

        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        start_tool = tools["start_agent"]
        start_wire = start_tool.model_dump(by_alias=True, exclude_none=True)
        assert len(json.dumps(start_wire).encode("utf-8")) < 2600
        start_meta = _as_dict(start_tool.meta)
        assert _as_dict(start_meta["ui"])["resourceUri"] == RUN_CARD_RESOURCE_URI
        assert start_meta["openai/outputTemplate"] == RUN_CARD_RESOURCE_URI

        refresh_tool = tools["run_card_state"]
        refresh_meta = _as_dict(refresh_tool.meta)
        assert _as_dict(refresh_meta["ui"]) == {
            "resourceUri": RUN_CARD_RESOURCE_URI,
            "visibility": ["app"],
        }
        assert refresh_meta["openai/widgetAccessible"] is True
        assert refresh_meta["openai/visibility"] == "private"
        assert refresh_tool.annotations is not None
        assert refresh_tool.annotations.read_only_hint is True

        for interactive in ("send_to_agent", "answer_prompt", "cancel"):
            assert _as_dict(tools[interactive].meta)["openai/widgetAccessible"] is True


# 3. Direct provider=antigravity without model: early session_model sync to run card,
#    office views (SQLite + live tails), and read_conversation timeline before terminal state!


_SLOW_AGY_SCRIPT = r"""
import json, os, sys, time
from pathlib import Path

gate = Path(os.environ["AGY_TEST_GATE"])
model_gate = Path(os.environ["AGY_MODEL_GATE"])
confirmed_marker = Path(os.environ["AGY_CONFIRMED_MARKER"])

def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()

for raw in sys.stdin:
    if not raw.strip():
        continue
    req = json.loads(raw)
    method = req.get("method")
    rid = req.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1,
            "agentInfo": {"name": "agy", "version": "1.6.0"},
        }})
    elif method == "session/new":
        # Wait before confirming model so test can verify unknown model before confirmation.
        deadline = time.monotonic() + 10
        while not model_gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "sessionId": "agy-live-1",
            "models": {
                "currentModelId": "gemini-4-neon-high",
                "availableModels": [{"modelId": "gemini-4-neon-high"}],
            },
            "configOptions": [
                {"id": "model", "category": "model", "currentValue": "gemini-4-neon"},
                {"id": "thought_level", "category": "thought_level", "currentValue": "high"},
            ],
        }})
    elif method == "session/prompt":
        confirmed_marker.write_text("confirmed", encoding="utf-8")
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "agy-live-1",
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "正在检查登录回归"}},
        }})
        deadline = time.monotonic() + 15
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
"""


@pytest.mark.asyncio
async def test_antigravity_direct_dispatch_syncs_session_model_to_card_office_and_timeline_before_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work = tmp_path / "repo"
    work.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    gate = tmp_path / "finish.gate"
    model_gate = tmp_path / "model.gate"
    confirmed_marker = tmp_path / "confirmed.marker"

    agy_exe = fake_cli_launcher(write_fake_cli(tmp_path, "agy", _SLOW_AGY_SCRIPT))
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("AGY_TEST_GATE", str(gate))
    monkeypatch.setenv("AGY_MODEL_GATE", str(model_gate))
    monkeypatch.setenv("AGY_CONFIRMED_MARKER", str(confirmed_marker))
    monkeypatch.delenv("GEMINI_HOME", raising=False)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    def _agy_exe(_self: AntigravityAdapter) -> str:
        return str(agy_exe)

    def _is_installed(_self: AdapterHooks) -> bool:
        return True

    monkeypatch.setattr(AntigravityAdapter, "executable_path", _agy_exe)
    monkeypatch.setattr(AdapterHooks, "is_installed", _is_installed)

    save_calls: list[str] = []
    orig_save = Record.save

    def spy_save(self: Record) -> None:
        save_calls.append(self.state.tasks[-1].reported_model or "" if self.state.tasks else "")
        orig_save(self)

    monkeypatch.setattr(Record, "save", spy_save)

    async with Client(mcp_server.mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "provider": "antigravity",
                        "prompt": "SECRET_PROMPT_NEVER_SHOW",
                        "role": "回归验证",
                    }
                ],
                "cwd": str(work),
                "title": "AGY 实测任务",
                "manager_session_id": "boss-agy-1",
                "wait": False,
            },
        )
        assert not started.is_error
        payload = _as_dict(started.structured_content)
        inv_id = str(payload["invocation_id"])
        conv_id = str(payload["conversation_id"])
        # Before confirmation, startup receipt stays unknown — never guessed!
        assert _as_dict(payload["identity"])["model_source"] == "unknown"

        meta = _as_dict(started.meta)
        assert _as_dict(meta["ui"])["resourceUri"] == RUN_CARD_RESOURCE_URI
        init_card = _as_dict(meta["agnRunCard"])
        token = str(init_card["token"])
        assert init_card["workers"][0]["model_name"] == "正在确认模型"
        assert "SECRET_PROMPT_NEVER_SHOW" not in json.dumps(init_card, ensure_ascii=False)

        # Unauthorized cross-workspace read_conversation must fail BEFORE sync_live_models runs.
        sync_called = 0
        orig_sync = Conversations.sync_live_models

        def spy_sync(self: Conversations, record: Record) -> bool:
            nonlocal sync_called
            sync_called += 1
            return orig_sync(self, record)

        monkeypatch.setattr(Conversations, "sync_live_models", spy_sync)
        denied_tl = await client.call_tool(
            "read_conversation",
            {"conversation_id": conv_id, "manager_session_id": "boss-OTHER"},
        )
        assert denied_tl.is_error
        assert sync_called == 0
        monkeypatch.setattr(Conversations, "sync_live_models", orig_sync)

        # Before agy confirms session_model, read_conversation timeline must also stay unknown.
        tl_before = _as_dict(
            (
                await client.call_tool(
                    "read_conversation",
                    {"conversation_id": conv_id, "manager_session_id": "boss-agy-1"},
                )
            ).structured_content
        )
        assert tl_before["tasks"][0]["identity"]["model_source"] == "unknown"

        # Now let agy complete session/new and emit session_model while the turn is STILL RUNNING.
        model_gate.write_text("go", encoding="utf-8")
        deadline = time.monotonic() + 10
        live_card: dict[str, Any] = {}
        while time.monotonic() < deadline:
            res = await client.call_tool(
                "run_card_state",
                {"token": token, "manager_session_id": "boss-agy-1"},
            )
            assert not res.is_error
            live_card = _as_dict(res.structured_content)
            if live_card["workers"][0]["model_name"] != "正在确认模型":
                break
            await asyncio.sleep(0.05)

        w0 = live_card["workers"][0]
        assert w0["status"] == "running"
        assert w0["model_name"] == "Gemini 4 Neon"
        assert w0["effort"] == "high"
        assert "Antigravity" not in json.dumps(live_card, ensure_ascii=False)

        # Existing read_conversation timeline and persisted office SQLite state must ALREADY
        # reflect gemini-4-neon-high BEFORE the task reaches terminal state!
        tl_mid = _as_dict(
            (
                await client.call_tool(
                    "read_conversation",
                    {"conversation_id": conv_id, "manager_session_id": "boss-agy-1"},
                )
            ).structured_content
        )
        mid_task = tl_mid["tasks"][0]
        assert mid_task["status"] == "running"
        assert mid_task["model"] == "gemini-4-neon-high"
        assert mid_task["identity"]["model_source"] == "native"
        assert "未记录模型" not in mid_task["identity"]["handle"]

        # Repeated reads/refreshes must NOT trigger duplicate SQLite saves for the same model.
        saves_after_confirm = len(save_calls)
        await client.call_tool(
            "run_card_state", {"token": token, "manager_session_id": "boss-agy-1"}
        )
        await client.call_tool(
            "read_conversation",
            {"conversation_id": conv_id, "manager_session_id": "boss-agy-1"},
        )
        assert len(save_calls) == saves_after_confirm

        # Release agy to finish cleanly and verify wait() STILL receives the unconsumed result!
        gate.write_text("done", encoding="utf-8")
        deadline = time.monotonic() + 10
        done_card: dict[str, Any] = {}
        while time.monotonic() < deadline:
            done_card = _as_dict(
                (
                    await client.call_tool(
                        "run_card_state",
                        {"token": token, "manager_session_id": "boss-agy-1"},
                    )
                ).structured_content
            )
            if done_card["terminal"]:
                break
            await asyncio.sleep(0.05)
        assert done_card["terminal"] is True
        assert done_card["status"] == "done"

        # Multiple refreshes after terminal state must NOT consume wait()!
        await client.call_tool(
            "run_card_state", {"token": token, "manager_session_id": "boss-agy-1"}
        )
        waited = _as_dict(
            (
                await client.call_tool(
                    "wait",
                    {"ids": [inv_id], "wait_seconds": 0, "manager_session_id": "boss-agy-1"},
                )
            ).structured_content
        )
        updates = _as_list(waited["updates"])
        assert len(updates) == 1
        assert updates[0]["invocation_id"] == inv_id
        assert updates[0]["status"] == "succeeded"
        tl_done = _as_dict(
            (
                await client.call_tool(
                    "read_conversation",
                    {"conversation_id": conv_id, "manager_session_id": "boss-agy-1"},
                )
            ).structured_content
        )
        assert tl_done["tasks"][0]["model"] == "gemini-4-neon-high"
        assert tl_done["tasks"][0]["identity"]["model_source"] == "native"


@pytest.mark.asyncio
async def test_terminal_unconfirmed_model_shows_unrecorded_instead_of_confirming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work = tmp_path / "repo"
    work.mkdir()
    fake_claude = _write_fake_claude_cli(
        tmp_path,
        'import json, sys\nprint(json.dumps({"type": "result", "subtype": "success", "result": "ok"}), flush=True)\n',
    )
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    def _claude_exe(_self: ClaudeAdapter) -> str:
        return str(fake_claude)

    def _is_installed(_self: AdapterHooks) -> bool:
        return True

    def _no_tui(_self: ClaudeAdapter, _req: InvocationRequest) -> bool:
        return False

    def _print_prepare(_self: ClaudeAdapter, req: InvocationRequest) -> Any:
        from agentnave.adapters.base import PreparedCommand

        return PreparedCommand((str(fake_claude),), req.cwd, req.prompt.encode("utf-8"))

    monkeypatch.setattr(ClaudeAdapter, "executable_path", _claude_exe)
    monkeypatch.setattr(AdapterHooks, "is_installed", _is_installed)
    monkeypatch.setattr(ClaudeAdapter, "_use_tui", _no_tui, raising=False)
    monkeypatch.setattr(ClaudeAdapter, "prepare", _print_prepare)

    async with Client(mcp_server.mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"provider": "claude", "role": "无模型回传", "prompt": "hi"}],
                "cwd": str(work),
                "manager_session_id": "boss-unconfirmed",
                "wait": False,
            },
        )
        assert not started.is_error
        card = _as_dict(_as_dict(started.meta)["agnRunCard"])
        assert card["workers"][0]["model_name"] == "正在确认模型"

        token = str(card["token"])
        deadline = time.monotonic() + 8
        done_card: dict[str, Any] = {}
        while time.monotonic() < deadline:
            done_card = _as_dict(
                (
                    await client.call_tool(
                        "run_card_state",
                        {"token": token, "manager_session_id": "boss-unconfirmed"},
                    )
                ).structured_content
            )
            if done_card["terminal"]:
                break
            await asyncio.sleep(0.05)
        assert done_card["terminal"] is True
        assert done_card["workers"][0]["model_name"] == "未记录模型"


@pytest.mark.asyncio
async def test_relay_stdio_forwards_run_card_resource_and_codex_meta(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    env = {
        **os.environ,
        "AGENTNAVE_DATA_DIR": str(data_dir),
        "AGENTNAVE_HOST": "codex",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-P", "-c", "from agentnave.relay import main; main()"],
        env=env,
    )
    async with Client(params) as client:
        listed = await client.list_resources()
        uris = [str(r.uri) for r in listed.resources]
        assert RUN_CARD_RESOURCE_URI in uris
        read = await client.read_resource(RUN_CARD_RESOURCE_URI)
        assert read.contents
        first = read.contents[0]
        assert first.mime_type == RUN_CARD_MIME_TYPE
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert _as_dict(tools["start_agent"].meta)["openai/outputTemplate"] == RUN_CARD_RESOURCE_URI
        assert _as_dict(tools["run_card_state"].meta)["openai/widgetAccessible"] is True


@pytest.mark.asyncio
async def test_worker_ask_reflected_in_card_without_consuming_wait_and_reply_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work = tmp_path / "repo"
    work.mkdir()
    ask_script = r"""
import json, os, subprocess, sys
res = subprocess.run(
    [sys.executable, "-m", "agentnave.collab.worker_cli", "ask", "确认继续部署？", "--context", "检查通过"],
    capture_output=True, text=True, check=False,
)
print(json.dumps({"type": "result", "subtype": "success", "result": f"reply:{res.stdout.strip()}"}), flush=True)
"""
    fake_claude = _write_fake_claude_cli(tmp_path, ask_script)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    def _claude_exe(_self: ClaudeAdapter) -> str:
        return str(fake_claude)

    def _is_installed(_self: AdapterHooks) -> bool:
        return True

    def _no_tui(_self: ClaudeAdapter, _req: InvocationRequest) -> bool:
        return False

    def _print_prepare(_self: ClaudeAdapter, req: InvocationRequest) -> Any:
        from agentnave.adapters.base import PreparedCommand

        return PreparedCommand((str(fake_claude),), req.cwd, req.prompt.encode("utf-8"))

    monkeypatch.setattr(ClaudeAdapter, "executable_path", _claude_exe)
    monkeypatch.setattr(AdapterHooks, "is_installed", _is_installed)
    monkeypatch.setattr(ClaudeAdapter, "_use_tui", _no_tui, raising=False)
    monkeypatch.setattr(ClaudeAdapter, "prepare", _print_prepare)

    async with Client(mcp_server.mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "provider": "claude",
                        "role": "执行确认",
                        "prompt": "do ask",
                        "enable_worker_channel": True,
                    }
                ],
                "cwd": str(work),
                "manager_session_id": "boss-ask-1",
                "wait": False,
            },
        )
        assert not started.is_error
        inv_id = str(_as_dict(started.structured_content)["invocation_id"])
        token = str(_as_dict(_as_dict(started.meta)["agnRunCard"])["token"])

        # Wait until worker_ask arrives in run_card_state.
        deadline = time.monotonic() + 10
        waiting_card: dict[str, Any] = {}
        while time.monotonic() < deadline:
            waiting_card = _as_dict(
                (
                    await client.call_tool(
                        "run_card_state",
                        {"token": token, "manager_session_id": "boss-ask-1"},
                    )
                ).structured_content
            )
            if waiting_card["waiting"]:
                break
            await asyncio.sleep(0.05)

        assert waiting_card["status"] == "waiting"
        assert waiting_card["workers"][0]["status"] == "waiting"
        wait_item = waiting_card["waiting"][0]
        assert wait_item["kind"] == "worker_ask"
        assert wait_item["can_reply"] is True
        assert "确认继续部署" in wait_item["question"]
        ask_id = str(wait_item["ask_id"])

        # Calling run_card_state again must NOT consume worker_ask notification for wait(0)!
        await client.call_tool(
            "run_card_state", {"token": token, "manager_session_id": "boss-ask-1"}
        )
        waited = _as_dict(
            (
                await client.call_tool(
                    "wait",
                    {"ids": [inv_id], "wait_seconds": 0, "manager_session_id": "boss-ask-1"},
                )
            ).structured_content
        )
        updates = _as_list(waited["updates"])
        assert any(u.get("reason") == "worker_ask_pending" for u in updates)
        assert any(
            any(a.get("ask_id") == ask_id for a in _as_list(u.get("worker_asks") or []))
            for u in updates
        )

        # Reply via real send_to_agent(mode="reply") and verify task finishes cleanly.
        replied = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": inv_id,
                "mode": "reply",
                "ask_id": ask_id,
                "message": "同意继续",
                "manager_session_id": "boss-ask-1",
            },
        )
        assert not replied.is_error

        deadline = time.monotonic() + 10
        done_card: dict[str, Any] = {}
        while time.monotonic() < deadline:
            done_card = _as_dict(
                (
                    await client.call_tool(
                        "run_card_state",
                        {"token": token, "manager_session_id": "boss-ask-1"},
                    )
                ).structured_content
            )
            if done_card["terminal"]:
                break
            await asyncio.sleep(0.05)
        assert done_card["terminal"] is True
        assert done_card["status"] == "done"


# 4. Mixed batch, security isolation, prompt/secret redaction, non-consuming wait,
#    server restart detection, cancel action, and no-UI fallback


_FAKE_CLAUDE_BATCH = r"""
import json, os, sys, time
from pathlib import Path

prompt = sys.stdin.buffer.read().decode("utf-8")
if "FAIL_ME" in prompt:
    print(json.dumps({"type": "result", "subtype": "error", "is_error": True, "result": "API_KEY=sk-secret9999999999999999 boom"}), flush=True)
    sys.exit(1)
if "HOLD_ME" in prompt:
    gate = Path(os.environ["HOLD_GATE"])
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "s-hold", "model": "claude-opus-4-6"}), flush=True)
    print(json.dumps({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "检查中 API_KEY=sk-leak1234567890123456"}}}), flush=True)
    deadline = time.monotonic() + 15
    while not gate.exists() and time.monotonic() < deadline:
        time.sleep(0.03)
    print(json.dumps({"type": "result", "subtype": "success", "session_id": "s-hold", "result": "held done"}), flush=True)
    sys.exit(0)
print(json.dumps({"type": "system", "subtype": "init", "session_id": "s-fast", "model": "claude-sonnet-4-6"}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "session_id": "s-fast", "result": "fast done"}), flush=True)
"""


@pytest.mark.asyncio
async def test_mixed_batch_isolation_redaction_cancel_and_restart_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    acct_dir = tmp_path / "acct-work"
    acct_dir.mkdir()
    (data_dir / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "工作账号",
                        "dir": str(acct_dir),
                        "managed": True,
                    }
                ],
                "default_labels": {"claude": "主号"},
            }
        ),
        encoding="utf-8",
    )
    gate = tmp_path / "hold.gate"
    fake_claude = _write_fake_claude_cli(tmp_path, _FAKE_CLAUDE_BATCH)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOLD_GATE", str(gate))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    def _claude_exe(_self: ClaudeAdapter) -> str:
        return str(fake_claude)

    def _is_installed(_self: AdapterHooks) -> bool:
        return True

    def _no_tui(_self: ClaudeAdapter, _req: InvocationRequest) -> bool:
        return False

    monkeypatch.setattr(ClaudeAdapter, "executable_path", _claude_exe)
    monkeypatch.setattr(AdapterHooks, "is_installed", _is_installed)
    # Run Claude in print mode for deterministic lightweight fake CLI execution.
    monkeypatch.setattr(ClaudeAdapter, "_use_tui", _no_tui, raising=False)
    orig_prepare = ClaudeAdapter.prepare

    def print_only_prepare(self: ClaudeAdapter, req: InvocationRequest) -> Any:
        from agentnave.adapters.base import PreparedCommand

        return PreparedCommand(
            (str(fake_claude),),
            req.cwd,
            req.prompt.encode("utf-8"),
        )

    monkeypatch.setattr(ClaudeAdapter, "prepare", print_only_prepare)
    assert orig_prepare is not None

    async with Client(mcp_server.mcp) as client:
        # Mixed batch: 1 running held task (named account), 1 quick failure, 1 invalid/not_started item.
        res = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "provider": "claude",
                        "account": "work",
                        "provider_options": {"model": "claude-opus-4-6", "effort": "high"},
                        "role": "修复代码",
                        "prompt": "HOLD_ME SUPER_SECRET_PROMPT_BODY_XYZ",
                    },
                    {
                        "provider": "claude",
                        "role": "单测检查",
                        "prompt": "FAIL_ME ANOTHER_RAW_PROMPT_BODY",
                    },
                    {
                        "provider": "claude",
                        "account": "nonexistent-acct",
                        "role": "异常成员",
                        "prompt": "SHOULD_NOT_START",
                    },
                ],
                "cwd": str(work),
                "manager_session_id": "boss-A",
                "wait": False,
            },
        )
        assert not res.is_error
        body = _as_dict(res.structured_content)
        results = _as_list(body["results"])
        assert len(results) == 3
        assert results[2]["status"] == "not_started"

        meta = _as_dict(res.meta)
        card = _as_dict(meta["agnRunCard"])
        token_a = str(card["token"])
        # No explicit title was passed: must NOT fall back to raw prompt text!
        serialized_init = json.dumps(card, ensure_ascii=False)
        assert "SUPER_SECRET_PROMPT_BODY_XYZ" not in serialized_init
        assert "ANOTHER_RAW_PROMPT_BODY" not in serialized_init
        assert str(acct_dir) not in serialized_init
        assert card["title"] == "3 个任务"

        # Platform and account never reach the card, not even the user's own label for it.
        w_hold = card["workers"][0]
        assert w_hold["model_name"] == "Opus 4.6"
        assert w_hold["effort"] == "high"
        assert "timeline_meta" not in w_hold
        for private in ("Claude Code", "工作账号", "主号", "nonexistent-acct"):
            assert private not in serialized_init
        assert card["workers"][2]["status"] == "not_started"
        assert card["workers"][2]["can_steer"] is False
        assert card["workers"][2]["can_cancel"] is False
        # V6: The card must NOT leak raw account handle or provider slug in not_started action/steps.
        assert "nonexistent-acct" not in card["workers"][2]["action"]
        assert "claude" not in card["workers"][2]["action"].lower()
        assert all("nonexistent-acct" not in s for s in card["workers"][2]["steps"])
        # M1/V3: Non-live-steer CLI (print-mode fake Claude) must NOT expose live-steer button.
        assert card["workers"][0]["can_steer"] is False

        # Cross-supervisor isolation: boss-B cannot read boss-A's token!
        cross = await client.call_tool(
            "run_card_state",
            {"token": token_a, "manager_session_id": "boss-B"},
        )
        assert cross.is_error
        assert "workspace" in str(cross.content).lower()

        # Tampered token rejected!
        tampered = token_a[:-4] + ("AAAA" if not token_a.endswith("AAAA") else "BBBB")
        bad = await client.call_tool(
            "run_card_state",
            {"token": tampered, "manager_session_id": "boss-A"},
        )
        assert bad.is_error

        # Wait until secret-containing progress / failure lands, verify secrets are masked.
        deadline = time.monotonic() + 8
        refreshed: dict[str, Any] = {}
        while time.monotonic() < deadline:
            refreshed = _as_dict(
                (
                    await client.call_tool(
                        "run_card_state",
                        {"token": token_a, "manager_session_id": "boss-A"},
                    )
                ).structured_content
            )
            if refreshed["workers"][1]["status"] == "failed":
                break
            await asyncio.sleep(0.05)
        refreshed_text = json.dumps(refreshed, ensure_ascii=False)
        assert "sk-secret9999999999999999" not in refreshed_text
        assert "sk-leak1234567890123456" not in refreshed_text
        assert refreshed["workers"][1]["status"] == "failed"

        # M2/V4: Cross-workspace card_token cancel is rejected; valid card_token cancel keeps supervisor wait unread!
        cross_cancel = await client.call_tool(
            "cancel",
            {
                "id": results[0]["invocation_id"],
                "card_token": token_a,
                "manager_session_id": "boss-B",
            },
        )
        assert cross_cancel.is_error

        cancel_res = await client.call_tool(
            "cancel",
            {
                "id": results[0]["invocation_id"],
                "card_token": token_a,
                "manager_session_id": "boss-A",
            },
        )
        assert not cancel_res.is_error
        after_cancel = _as_dict(
            (
                await client.call_tool(
                    "run_card_state",
                    {"token": token_a, "manager_session_id": "boss-A"},
                )
            ).structured_content
        )
        assert after_cancel["workers"][0]["status"] == "cancelled"
        assert after_cancel["terminal"] is True
        assert after_cancel["actions"]["can_cancel"] is False
        # Supervisor's inbox wait (without explicit ids!) STILL receives the cancelled worker!
        inbox_wait = _as_dict(
            (
                await client.call_tool(
                    "wait",
                    {"wait_seconds": 0, "manager_session_id": "boss-A"},
                )
            ).structured_content
        )
        inbox_updates = _as_list(inbox_wait["updates"])
        assert any(
            u.get("invocation_id") == results[0]["invocation_id"] and u.get("status") == "cancelled"
            for u in inbox_updates
        )

        # Simulate server restart (new _BOOT_ID) -> truthful disconnected state, no leak.
        monkeypatch.setattr(mcp_run_card, "_BOOT_ID", "restarted999")
        restarted = _as_dict(
            (
                await client.call_tool(
                    "run_card_state",
                    {"token": token_a, "manager_session_id": "boss-A"},
                )
            ).structured_content
        )
        assert restarted["status"] == "disconnected"
        assert restarted["reason"] == "server_restarted"
        assert restarted["terminal"] is True
        assert restarted["workers"] == []

        # No-UI fallback: start_agent(wait=true) keeps meta=None and normal wait payload.
        monkeypatch.setattr(mcp_run_card, "_BOOT_ID", "fresh000111")
        sync_res = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "QUICK_SYNC"}],
                "cwd": str(work),
                "manager_session_id": "boss-A",
                "wait": True,
            },
        )
        assert not sync_res.is_error
        assert "ui" not in (sync_res.meta or {})
        assert "agnRunCard" not in (sync_res.meta or {})
        sync_payload = _as_dict(sync_res.structured_content)
        assert "wait" in sync_payload

        # Optional card-build failure must NEVER swallow a successful start_agent receipt!
        from agentnave import mcp_dispatch

        def broken_card(*_args: object, **_kwargs: object) -> dict[str, Any]:
            raise RuntimeError("card projection exploded")

        monkeypatch.setattr(mcp_dispatch, "build_initial_run_card", broken_card)
        degraded = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "STILL_SUCCEEDS"}],
                "cwd": str(work),
                "manager_session_id": "boss-A",
                "wait": False,
            },
        )
        assert not degraded.is_error
        assert "ui" not in (degraded.meta or {})
        assert "agnRunCard" not in (degraded.meta or {})
        degraded_payload = _as_dict(degraded.structured_content)
        assert degraded_payload["status"] == "running"
        assert degraded_payload["invocation_id"]
        # Clean up the started task.
        await client.call_tool(
            "wait", {"ids": [degraded_payload["invocation_id"]], "manager_session_id": "boss-A"}
        )


# 5. Interactive UI & DOM privacy/XSS/mode-switch/theme/disconnect check via Node


def test_run_card_html_ui_interactions_privacy_xss_and_terminal_stop() -> None:
    node = shutil.which("node")
    assert node is not None, "node is required for run_card.html interactive DOM test"
    html_path = Path(__file__).resolve().parents[1] / "src" / "agentnave" / "run_card.html"

    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
const m = html.match(/<script>([\s\S]*?)<\/script>/);
assert.ok(m, 'inline script must exist');

// Minimal DOM supporting ShadowRoot, template innerHTML parsing, querySelector, attributes & events.
class Node {
  constructor(nodeType, nodeName) {
    this.nodeType = nodeType;
    this.nodeName = nodeName;
    this.tagName = nodeType === 1 ? nodeName : undefined;
    this.namespaceURI = 'http://www.w3.org/1999/xhtml';
    this.childNodes = [];
    this.parentNode = null;
    this.parentElement = null;
    this._listeners = new Map();
    this.isConnected = true;
  }
  appendChild(child) {
    if (child.nodeType === 11) {
      for (const c of [...child.childNodes]) this.appendChild(c);
      return child;
    }
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    child.parentElement = this.nodeType === 1 ? this : null;
    this.childNodes.push(child);
    return child;
  }
  insertBefore(child, ref) {
    if (child.parentNode) child.parentNode.removeChild(child);
    const idx = this.childNodes.indexOf(ref);
    child.parentNode = this;
    child.parentElement = this.nodeType === 1 ? this : null;
    if (idx === -1) this.childNodes.push(child);
    else this.childNodes.splice(idx, 0, child);
    return child;
  }
  replaceChild(next, old) {
    const idx = this.childNodes.indexOf(old);
    if (idx >= 0) {
      old.parentNode = null;
      next.parentNode = this;
      next.parentElement = this.nodeType === 1 ? this : null;
      this.childNodes[idx] = next;
    }
    return old;
  }
  removeChild(child) {
    const idx = this.childNodes.indexOf(child);
    if (idx >= 0) {
      this.childNodes.splice(idx, 1);
      child.parentNode = null;
      child.parentElement = null;
    }
    return child;
  }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }
  dispatchEvent(ev) {
    ev.target = ev.target || this;
    let cur = this;
    while (cur) {
      const fns = cur._listeners.get(ev.type) || [];
      for (const fn of [...fns]) fn(ev);
      cur = cur.parentNode;
    }
  }
  get textContent() {
    if (this.nodeType === 3) return this.nodeValue;
    return this.childNodes.map(c => c.textContent).join('');
  }
  set textContent(v) {
    this.childNodes = [];
    if (v !== '' && v !== null && v !== undefined) {
      const t = new Node(3, '#text');
      t.nodeValue = String(v);
      this.appendChild(t);
    }
  }
}

class Element extends Node {
  constructor(tag) {
    super(1, tag.toUpperCase());
    this._attrs = new Map();
    this.style = {};
    this.value = '';
    this.disabled = false;
    this.hidden = false;
    this.shadowRoot = null;
    this.scrollHeight = 120;
    this.offsetHeight = 120;
  }
  get attributes() {
    return [...this._attrs.entries()].map(([name, value]) => ({ name, value }));
  }
  setAttribute(k, v) { this._attrs.set(k, String(v)); }
  getAttribute(k) { return this._attrs.has(k) ? this._attrs.get(k) : null; }
  hasAttribute(k) { return this._attrs.has(k); }
  removeAttribute(k) { this._attrs.delete(k); }
  get id() { return this.getAttribute('id') || ''; }
  set id(v) { this.setAttribute('id', v); }
  get className() { return this.getAttribute('class') || ''; }
  set className(v) { this.setAttribute('class', v); }
  get classList() {
    const self = this;
    return {
      toggle(cls, force) {
        const set = new Set((self.className || '').split(/\s+/).filter(Boolean));
        const on = force === undefined ? !set.has(cls) : Boolean(force);
        if (on) set.add(cls); else set.delete(cls);
        self.className = [...set].join(' ');
      },
      contains(cls) { return (self.className || '').split(/\s+/).includes(cls); },
    };
  }
  attachShadow() {
    this.shadowRoot = new Element('#shadow-root');
    this.shadowRoot.nodeType = 11;
    this.shadowRoot.activeElement = null;
    return this.shadowRoot;
  }
  focus() { doc.activeElement = this; }
  contains(node) {
    for (let cur = node; cur; cur = cur.parentNode) if (cur === this) return true;
    return false;
  }
  getBoundingClientRect() { return { width: 640, height: 180 }; }
  matches(sel) {
    if (sel === 'button[data-action]') return this.tagName === 'BUTTON' && this.hasAttribute('data-action');
    if (sel.startsWith('#')) return this.id === sel.slice(1);
    if (sel.startsWith('.')) return this.classList.contains(sel.slice(1));
    if (sel.includes('[data-action="')) {
      const a = sel.match(/data-action="([^"]+)"/)[1];
      return this.getAttribute('data-action') === a;
    }
    return this.tagName === sel.toUpperCase();
  }
  closest(sel) {
    let cur = this;
    while (cur && cur.nodeType === 1) {
      if (cur.matches(sel)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (n) => {
      for (const c of n.childNodes) {
        if (c.nodeType === 1) {
          if (c.matches(sel)) out.push(c);
          walk(c);
        }
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  get innerHTML() { return serialize(this); }
  set innerHTML(raw) {
    this.childNodes = [];
    const parsed = parseHtml(String(raw));
    for (const c of parsed.childNodes) this.appendChild(c);
  }
}

function unescapeHtml(s) {
  return s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
}

function parseHtml(src) {
  const root = new Element('#fragment');
  root.nodeType = 11;
  const stack = [root];
  const voidTags = new Set(['br', 'hr', 'img', 'input', 'path', 'rect', 'circle']);
  const re = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9-]+)\s*>|<([a-zA-Z0-9-]+)((?:\s+[^>"'=]+(?:="[^"]*"|='[^']*'|=\S+)?)*)\s*(\/?)>|([^<]+)/g;
  let match;
  while ((match = re.exec(src))) {
    if (match[1]) {
      const closing = match[1].toUpperCase();
      while (stack.length > 1 && stack[stack.length - 1].tagName !== closing) stack.pop();
      if (stack.length > 1) stack.pop();
    } else if (match[2]) {
      const tag = match[2].toLowerCase();
      const el = new Element(tag);
      const attrs = match[3] || '';
      const attrRe = /([a-zA-Z0-9_:-]+)(?:=(?:"([^"]*)"|'([^']*)'|(\S+)))?/g;
      let am;
      while ((am = attrRe.exec(attrs))) {
        el.setAttribute(am[1], unescapeHtml(am[2] ?? am[3] ?? am[4] ?? ''));
      }
      stack[stack.length - 1].appendChild(el);
      if (!match[4] && !voidTags.has(tag)) stack.push(el);
    } else if (match[5]) {
      const t = new Node(3, '#text');
      t.nodeValue = unescapeHtml(match[5]);
      stack[stack.length - 1].appendChild(t);
    }
  }
  return root;
}

function serialize(node) {
  if (node.nodeType === 3) return node.nodeValue;
  return node.childNodes.map(c => {
    if (c.nodeType === 3) return c.nodeValue;
    const attrs = c.attributes.map(a => `${a.name}="${a.value}"`).join(' ');
    return `<${c.tagName.toLowerCase()}${attrs ? ' ' + attrs : ''}>${serialize(c)}</${c.tagName.toLowerCase()}>`;
  }).join('');
}

const docEl = new Element('html');
const pageEl = new Element('main');
pageEl.className = 'page';
const cardHost = new Element('div');
cardHost.id = 'card-host';
const modalBackdrop = new Element('div');
modalBackdrop.id = 'modal-backdrop';
modalBackdrop.hidden = true;
pageEl.appendChild(cardHost);
docEl.appendChild(pageEl);
docEl.appendChild(modalBackdrop);

const doc = {
  readyState: 'complete',
  hidden: false,
  documentElement: docEl,
  activeElement: null,
  _listeners: new Map(),
  createElement(tag) {
    const el = new Element(tag);
    if (tag.toLowerCase() === 'template') {
      el.content = new Element('#fragment');
      el.content.nodeType = 11;
      Object.defineProperty(el, 'innerHTML', {
        set(v) { el.content = parseHtml(String(v)); },
        get() { return serialize(el.content); },
      });
    }
    return el;
  },
  getElementById(id) { return id === 'card-host' ? cardHost : id === 'modal-backdrop' ? modalBackdrop : null; },
  querySelector(sel) { return docEl.querySelector(sel); },
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  },
  dispatchEvent(ev) {
    const fns = this._listeners.get(ev.type) || [];
    for (const fn of [...fns]) fn(ev);
  },
};

let api = null;
const posted = [];
const winListeners = new Map();
const sandbox = {
  document: doc,
  console,
  setTimeout,
  clearTimeout,
  setInterval,
  clearInterval,
  Date,
  Promise,
  Object,
  Array,
  Number,
  String,
  Boolean,
  Math,
  JSON,
  Error,
  __AGN_RUN_CARD_TEST__(hooks) { api = hooks; },
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.parent = { postMessage(msg) { posted.push(msg); } };
sandbox.addEventListener = (type, fn) => {
  if (!winListeners.has(type)) winListeners.set(type, []);
  winListeners.get(type).push(fn);
};
function dispatchWin(type, ev) {
  for (const fn of [...(winListeners.get(type) || [])]) fn(ev);
}
sandbox.matchMedia = () => ({ matches: false });

vm.runInNewContext(m[1], sandbox);
assert.ok(api, 'test hooks must initialize');
api.setBridgeReady(true);

const calls = [];
api.setCallToolOverride(async (name, args) => {
  calls.push({ name, args });
  if (name === 'run_card_state') {
    return { structuredContent: { ...sampleCard, terminal: true, status: 'done', active_count: 0, done_count: 2, waiting: [], actions: { can_cancel: false } } };
  }
  return { structuredContent: { ok: true } };
});

const sampleCard = {
  token: 'agnc1.demo.sig',
  title: '安全任务 <script>evil()</script>',
  status: 'waiting',
  terminal: false,
  elapsed_ms: 15000,
  done_count: 0,
  active_count: 2,
  actions: { can_cancel: true },
  waiting: [{
    kind: 'worker_ask',
    invocation_id: 'inv-1',
    worker_label: 'Gemini 4 Neon',
    role: '复现问题',
    ask_id: 'ask-42',
    question: '确认继续？<img src=x onerror=alert(1)>',
    context: '',
    can_reply: true,
  }],
  workers: [
    {
      id: 'inv-1',
      invocation_id: 'inv-1',
      status: 'waiting',
      model_name: 'Gemini 4 Neon',
      effort: 'high',
      fast: false,
      role: '复现问题',
      elapsed_ms: 15000,
      action: '等待答复',
      steps: ['读取日志', '定位回归'],
      note: '',
      can_steer: true,
      can_cancel: true,
      timeline_meta: { platform: 'Antigravity', account: '秘密测试账号别名' },
    },
    {
      id: 'inv-2',
      invocation_id: 'inv-2',
      status: 'running',
      model_name: 'Opus 4.6',
      effort: 'medium',
      fast: true,
      role: '修复代码',
      elapsed_ms: 11000,
      action: '编写修复补丁',
      steps: [],
      note: '',
      can_steer: false,
      can_cancel: true,
      timeline_meta: { platform: 'Claude Code', account: '工作号' },
    },
  ],
};

api.ingestToolResult({ _meta: { agnRunCard: sampleCard, agnRunCardSessionId: 'sess-1' } });
const shadow = api.getMount().shadow;

// 1. Every member is one bubble: role above model, no XSS. Whatever a payload still says about
// platform or account (the sample does on purpose) never reaches the page, folded or open.
const cardHtml = shadow.innerHTML;
const find = (sel, root = shadow) => root.querySelectorAll(sel);
const textOf = (sel, root = shadow) => find(sel, root).map(n => n.textContent.trim());
const noPrivate = (when) => {
  for (const word of ['Antigravity', 'Claude Code', '秘密测试账号别名', '工作号']) {
    assert.ok(!shadow.innerHTML.includes(word), `${when} must not leak ${word}`);
  }
};
assert.equal(find('.msg').length, 2);
assert.deepEqual(textOf('.m-name'), ['复现问题', '修复代码']);
assert.deepEqual(textOf('.m-model'), ['Gemini 4 Neon · high', 'Opus 4.6 · medium · fast']);
assert.deepEqual(textOf('.m-ava'), ['复', '修']);
assert.deepEqual(textOf('.since'), ['15s', '11s']);
noPrivate('folded card');
assert.equal(shadow.querySelectorAll('script').length, 0, 'XSS script tag must not exist');
assert.equal(shadow.querySelectorAll('img').length, 0, 'XSS img tag must not exist');
// Worker 2 has can_steer=false -> must not show fake steer button!
const steerBtns = shadow.querySelectorAll('button[data-action="steer"]');
assert.equal(steerBtns.length, 1);
assert.equal(steerBtns[0].getAttribute('data-id'), 'inv-1');
// No simulation reset/rerun button, and no second view to switch to.
assert.equal(shadow.querySelectorAll('button[data-action="reset"]').length, 0);
assert.equal(shadow.querySelectorAll('button[data-action="toggle-mode"]').length, 0);
assert.ok(!cardHtml.includes('时轨'));

// 2. Opening a member adds its steps, unnumbered, and repeats nothing already on show.
api.handleCardAction('select', 'inv-1');
assert.deepEqual(textOf('li'), ['读取日志', '定位回归']);
assert.equal(find('.strip')[0].getAttribute('aria-expanded'), 'true');
noPrivate('open member');
api.handleCardAction('select', 'inv-1');
assert.equal(find('li').length, 0);
assert.equal(find('.strip')[0].getAttribute('aria-expanded'), 'false');

// 3. Theme switch via host-context-changed
api.applyHostContext({ theme: 'dark' });
assert.equal(cardHost.getAttribute('data-theme'), 'dark');
api.applyHostContext({ theme: 'light' });
assert.equal(cardHost.getAttribute('data-theme'), 'light');

// 4. Steer requires confirmation before calling send_to_agent
api.handleCardAction('steer', 'inv-1');
assert.equal(modalBackdrop.hidden, false);
assert.equal(calls.length, 0, 'opening modal must not invoke tool before confirm');
const ta = modalBackdrop.querySelector('textarea');
ta.value = '优先检查边界用例';
const confirmSteer = modalBackdrop.querySelector('.btn-primary');
confirmSteer.dispatchEvent({ type: 'click' });

(async () => {
  await new Promise(r => setTimeout(r, 20));
  assert.equal(calls[0].name, 'send_to_agent');
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].args)), {
    invocation_id: 'inv-1',
    mode: 'steer',
    fallback: 'queue',
    message: '优先检查边界用例',
    manager_session_id: 'sess-1',
  });
  // Refresh returned terminal=true -> timers must be stopped!
  assert.equal(calls[1].name, 'run_card_state');
  assert.equal(api.getApp().pollTimer, null, 'polling must stop on terminal state');
  assert.equal(api.getApp().tickTimer, null, 'ticker must stop on terminal state');

  // 4b. Answer modal (worker_ask) & Cancel modal confirmation
  api.applyCardSnapshot(sampleCard, false);
  api.handleCardAction('answer', 'ask-42');
  assert.equal(modalBackdrop.hidden, false);
  modalBackdrop.querySelector('textarea').value = '同意按方案 B';
  modalBackdrop.querySelector('.btn-primary').dispatchEvent({ type: 'click' });
  await new Promise(r => setTimeout(r, 20));
  assert.equal(calls[2].name, 'send_to_agent');
  assert.deepEqual(JSON.parse(JSON.stringify(calls[2].args)), {
    invocation_id: 'inv-1',
    mode: 'reply',
    ask_id: 'ask-42',
    message: '同意按方案 B',
    manager_session_id: 'sess-1',
  });

  api.applyCardSnapshot(sampleCard, false);
  api.handleCardAction('cancel');
  assert.equal(modalBackdrop.hidden, false);
  modalBackdrop.querySelector('.btn-danger').dispatchEvent({ type: 'click' });
  await new Promise(r => setTimeout(r, 20));
  const cancelCallObjs = calls.slice(4).filter(c => c.name === 'cancel');
  assert.deepEqual(cancelCallObjs.map(c => c.args.id).sort(), ['inv-1', 'inv-2']);
  assert.ok(cancelCallObjs.every(c => c.args.card_token === 'agnc1.demo.sig' && c.args.manager_session_id === 'sess-1'));

  // 4c. V5: doSteer must surface delivery_unknown / voided instead of silently closing!
  api.setCallToolOverride(async (name, args) => {
    calls.push({ name, args });
    if (name === 'send_to_agent') {
      return { structuredContent: { invocation_id: 'inv-1', mode: 'steer', delivery_status: 'delivery_unknown' } };
    }
    return { structuredContent: sampleCard };
  });
  api.applyCardSnapshot(sampleCard, false);
  api.handleCardAction('steer', 'inv-1');
  modalBackdrop.querySelector('textarea').value = '检查交付未知';
  modalBackdrop.querySelector('.btn-primary').dispatchEvent({ type: 'click' });
  await new Promise(r => setTimeout(r, 20));
  assert.equal(modalBackdrop.hidden, false, 'modal must stay open on delivery_unknown');
  assert.ok(modalBackdrop.innerHTML.includes('送达状态未知'));
  // Close modal manually via Esc (must ignore Esc during IME composition!)
  doc.dispatchEvent({ type: 'keydown', key: 'Escape', isComposing: true, preventDefault() {} });
  assert.equal(modalBackdrop.hidden, false, 'IME Esc must not close modal');
  doc.dispatchEvent({ type: 'keydown', key: 'Escape', isComposing: false, preventDefault() {} });
  assert.equal(modalBackdrop.hidden, true);

  // 4c-2. An open dialog must raise the reported height above the short card, for every later
  // report (errors, card refreshes), and closing it must restore the card height.
  const reported = () => posted.filter(p => p.method === 'ui/notifications/size-changed').at(-1).params.height;
  const pageRect = pageEl.getBoundingClientRect;
  pageEl.getBoundingClientRect = () => ({ width: 640, height: 140 });
  api.applyCardSnapshot(sampleCard, false);
  assert.equal(reported(), 140);
  for (const [action, id] of [['steer', 'inv-1'], ['answer', 'ask-42'], ['cancel', undefined]]) {
    api.handleCardAction(action, id);
    const opened = reported();
    // Mock DOM: head 180 + body scrollHeight 120 + foot 180, plus dialog margins.
    assert.ok(opened >= 480, `${action} dialog must report its own height, got ${opened}`);
    api.applyCardSnapshot(sampleCard, false);
    assert.equal(reported(), opened, 'card refresh must not shrink an open dialog');
    modalBackdrop.querySelector('.modal-body').scrollHeight = 160;
    api.applyCardSnapshot(sampleCard, false);
    assert.equal(reported(), opened + 40, 'taller dialog content must raise the height');
    api.closeModal();
    assert.equal(reported(), 140, 'closing must restore the card height');
  }
  pageEl.getBoundingClientRect = pageRect;

  // 4c-3. Queued receipts are reported as such and survive the follow-up refresh; failures
  // are explained without the tool prefix, unknown ones keep their diagnosable text.
  let steerReply = null;
  api.setCallToolOverride(async (name) => {
    if (name !== 'send_to_agent') return { structuredContent: sampleCard };
    if (steerReply instanceof Error) throw steerReply;
    return steerReply;
  });
  const steerOnce = async (reply) => {
    steerReply = reply;
    api.handleCardAction('steer', 'inv-1');
    modalBackdrop.querySelector('textarea').value = '使用 computer use';
    modalBackdrop.querySelector('.btn-primary').dispatchEvent({ type: 'click' });
    await new Promise(r => setTimeout(r, 20));
  };
  const queued = (effect) => ({ structuredContent: { delivery_status: 'queued', takes_effect: effect } });
  await steerOnce(queued('next_wake'));
  assert.equal(modalBackdrop.hidden, true);
  assert.ok(shadow.innerHTML.includes('插话已送达，组长会马上处理'));
  await steerOnce(queued('next_turn'));
  assert.ok(shadow.innerHTML.includes('插话已排队，本轮结束后处理'));
  assert.ok(!shadow.innerHTML.includes('已送达'), 'queued must not claim live delivery');
  await steerOnce({ structuredContent: { delivery_status: 'delivered', takes_effect: 'current_turn' } });
  assert.ok(!shadow.innerHTML.includes('插话已排队'), 'a later live steer must clear the old notice');

  const failure = (text) => ({ isError: true, content: [{ type: 'text', text }] });
  const prefix = 'Error executing tool send_to_agent: send_to_agent failed: ';
  for (const [reply, expected] of [
    [failure(prefix + 'invocation has ended or is stopping'), '任务已结束或正在停止'],
    [failure(prefix + 'Invocation inv-1 is no longer running'), '任务已结束或正在停止'],
    [failure(prefix + 'Task inv-1 already has 8 queued messages'), '排队的消息已满'],
    [new Error(prefix + "'Unknown or non-task invocation_id inv-1'"), '服务可能已重启'],
    [failure(prefix + 'boom 42'), 'send_to_agent failed: boom 42'],
  ]) {
    await steerOnce(reply);
    const shown = modalBackdrop.querySelector('.modal-error').textContent;
    assert.ok(shown.includes(expected), shown);
    assert.ok(!shown.includes('Error executing tool'), shown);
    api.closeModal();
  }

  // 4d. M5/V1: Truncated native_permission must NOT offer allow option!
  api.applyCardSnapshot({
    ...sampleCard,
    waiting: [{
      kind: 'native_permission',
      invocation_id: 'inv-1',
      worker_label: 'Gemini 4 Neon',
      role: '执行命令',
      prompt_id: 'p1234567890abcdef1234567890abcde',
      question: '请求权限：Bash',
      detail: 'echo hi\nrm -rf /tmp/x',
      detail_truncated: true,
      can_reply: true,
    }],
  }, false);
  api.handleCardAction('answer', 'p1234567890abcdef1234567890abcde');
  assert.equal(modalBackdrop.hidden, false);
  assert.ok(!modalBackdrop.innerHTML.includes('允许（仅本次）'), 'truncated permission must disable allow');
  assert.ok(modalBackdrop.innerHTML.includes('已被截断'));
  doc.dispatchEvent({ type: 'keydown', key: 'Escape', isComposing: false, preventDefault() {} });

  // 4e. M3/V2: Multi-select native_question preserves exact answer_key and multi-select values!
  const answerCalls = [];
  api.setCallToolOverride(async (name, args) => {
    answerCalls.push({ name, args });
    return { structuredContent: { ...sampleCard, terminal: true, status: 'done', waiting: [], active_count: 0, done_count: 2 } };
  });
  api.applyCardSnapshot({
    ...sampleCard,
    waiting: [{
      kind: 'native_question',
      invocation_id: 'inv-1',
      worker_label: 'Gemini 4 Neon',
      role: '确认方案',
      prompt_id: 'p1234567890abcdef1234567890abcdf',
      question: '第一行\n第二行问题？',
      questions: [{
        question: '第一行\n第二行问题？',
        answer_key: '第一行\n第二行问题？',
        multi_select: true,
        options: [
          { label: '方案A', value: '方案A', description: '' },
          { label: '方案B', value: '方案B', description: '' },
        ],
      }],
      can_reply: true,
    }],
  }, false);
  api.handleCardAction('answer', 'p1234567890abcdef1234567890abcdf');
  const checks = modalBackdrop.querySelectorAll('.choice-item');
  assert.equal(checks.length, 2);
  // First option is pre-selected; click second option to select BOTH!
  checks[1].dispatchEvent({ type: 'click' });
  modalBackdrop.querySelector('.btn-primary').dispatchEvent({ type: 'click' });
  await new Promise(r => setTimeout(r, 20));
  assert.equal(answerCalls[0].name, 'answer_prompt');
  assert.deepEqual(JSON.parse(JSON.stringify(answerCalls[0].args.answers)), {
    '第一行\n第二行问题？': '方案A, 方案B',
  });

  // 4e-2. Each waiting item stands in its own member's bubble and is answered by itself; one that
  // the card may not answer says why instead of offering a button.
  const permission = {
    kind: 'native_permission', invocation_id: 'inv-2', worker_label: 'Opus 4.6', role: '修复代码',
    prompt_id: 'perm-1', question: '请求权限：Bash', detail: 'ls', detail_truncated: false, can_reply: true,
  };
  const several = {
    ...sampleCard,
    waiting: [sampleCard.waiting[0], permission,
      { ...permission, prompt_id: 'perm-2', question: '请求权限：Edit', can_reply: false, reply_blocked_reason: '请到主对话答复这一项' }],
    workers: [sampleCard.workers[0], { ...sampleCard.workers[1], status: 'waiting', action: '待答复' }],
  };
  api.applyCardSnapshot(several, false);
  const [firstMember, secondMember] = find('.msg');
  assert.deepEqual(textOf('.ask-q', firstMember), ['确认继续？<img src=x onerror=alert(1)>']);
  assert.deepEqual(textOf('.ask-q', secondMember), ['请求权限：Bash', '请求权限：Edit']);
  assert.deepEqual(textOf('.ask-why'), ['请到主对话答复这一项']);
  assert.deepEqual(find('button[data-action="answer"]').map(b => b.getAttribute('data-id')), ['ask-42', 'perm-1']);
  api.handleCardAction('answer', 'perm-2');
  assert.equal(modalBackdrop.hidden, true, 'a blocked item must not open a dialog');

  // 4e-3. Permission: denying is chosen and focused beforehand, and is what gets sent.
  answerCalls.length = 0;
  api.handleCardAction('answer', 'perm-1');
  const decisions = () => modalBackdrop.querySelectorAll('.choice-item');
  assert.deepEqual(decisions().map(b => [b.getAttribute('data-value'), b.getAttribute('aria-checked')]), [['allow', 'false'], ['deny', 'true']]);
  assert.equal(doc.activeElement, decisions()[1]);
  modalBackdrop.querySelector('.btn-primary').dispatchEvent({ type: 'click' });
  await new Promise(r => setTimeout(r, 20));
  assert.deepEqual(JSON.parse(JSON.stringify(answerCalls[0].args)), {
    invocation_id: 'inv-2', prompt_id: 'perm-1', manager_session_id: 'sess-1', decision: 'deny',
  });

  // 4e-4. Options that allow a custom answer get one: single choice sends it alone, several join
  // it, and the comma, empty and length rules hold before anything is sent.
  const options = ['方案A', '方案B'].map(label => ({ label, value: label, description: '' }));
  const askCustom = (multi, allow = true) => {
    answerCalls.length = 0;
    api.applyCardSnapshot({ ...sampleCard, waiting: [{
      kind: 'native_question', invocation_id: 'inv-1', worker_label: 'Gemini 4 Neon', role: '复现问题',
      prompt_id: 'q-1', question: '选哪个？', can_reply: true,
      questions: [{ question: '选哪个？', answer_key: '选哪个？', multi_select: multi, allow_custom: allow, options }],
    }] }, false);
    api.handleCardAction('answer', 'q-1');
    return modalBackdrop.querySelectorAll('.choice-item');
  };
  const submitAnswer = async () => {
    modalBackdrop.querySelector('.btn-primary').dispatchEvent({ type: 'click' });
    await new Promise(r => setTimeout(r, 20));
    return answerCalls[0]?.args.answers?.['选哪个？'];
  };
  const shownError = () => modalBackdrop.querySelector('.modal-error').textContent;
  assert.equal(askCustom(false, false).length, 2, 'no custom answer where the CLI takes none');
  api.closeModal();

  let picks = askCustom(false);
  assert.equal(picks.length, 3);
  const own = () => modalBackdrop.querySelector('textarea');
  assert.equal(own().hidden, true);
  assert.equal(own().maxLength, 4000);
  picks[2].dispatchEvent({ type: 'click' });
  assert.equal(own().hidden, false);
  assert.equal(await submitAnswer(), undefined);
  assert.ok(shownError().includes('请完整填写'));
  own().value = '  先灰度, 再全量  ';
  assert.equal(await submitAnswer(), '先灰度, 再全量');

  picks = askCustom(true);
  picks[2].dispatchEvent({ type: 'click' });
  own().value = '甲,乙';
  assert.equal(await submitAnswer(), undefined);
  assert.ok(shownError().includes('逗号'));
  own().value = '长'.repeat(3999);
  assert.equal(await submitAnswer(), undefined, 'joined answers share the 4000 limit');
  assert.ok(shownError().includes('过长'));
  own().value = '方案C';
  assert.equal(await submitAnswer(), '方案A, 方案C');

  // 4e-5. Every status has its own words and a sign of the office; how it ended is said once.
  const words = {
    running: ['进行中', 'run'], waiting: ['待答复', 'ask'], done: ['已完成', 'done'], failed: ['失败', 'bad'], blocked: ['受阻', 'bad'],
    cancelled: ['已取消', 'off'], not_started: ['未启动', 'off'], disconnected: ['已断开', 'off'],
  };
  for (const [status, [word, tone]] of Object.entries(words)) {
    const base = { ...sampleCard.workers[1], status, action: status === 'running' ? 'read_file' : word, elapsed_ms: 65000 };
    api.applyCardSnapshot({ ...sampleCard, title: '修复代码', terminal: true, waiting: [], active_count: 0, workers: [base] }, false);
    assert.equal(find('.msg')[0].getAttribute('aria-label'), `修复代码，Opus 4.6 · medium · fast，${word}`);
    assert.equal(find('.sign').length, 1);
    assert.equal(find('.sign')[0].getAttribute('data-tone'), tone);
    assert.equal(find('.strip-text')[0].textContent, status === 'running' ? 'read_file' : word);
    // Only a running lone card needs the word beside its gear; the other states already say theirs.
    assert.deepEqual(textOf('.state'), status === 'running' ? ['进行中'] : []);
    assert.equal(find('.said').length, 0, 'the word must not be repeated below');
    assert.deepEqual(textOf('.since'), ['not_started', 'disconnected'].includes(status) ? [] : ['1m05s']);
    // A lone member already says its title, time and end: no header beside it.
    assert.equal(find('.hd').length, 0);
  }
  api.applyCardSnapshot({ ...sampleCard, title: '修复登录', terminal: true, waiting: [], active_count: 0, workers: [sampleCard.workers[1]] }, false);
  assert.deepEqual(textOf('.title'), ['修复登录']);
  assert.equal(find('.sum').length, 0);
  // Nothing reported yet: the word stands once, not twice.
  api.applyCardSnapshot({ ...sampleCard, title: '修复登录', waiting: [], workers: [{ ...sampleCard.workers[0], status: 'running', action: '' }] }, false);
  assert.deepEqual([textOf('.state'), textOf('.strip-text')], [['进行中'], ['']]);
  assert.equal(find('.since').length, 1);
  api.applyCardSnapshot(sampleCard, false);
  assert.equal(find('.state').length, 0, 'the summary line of a shared card already says it');

  // 4f. M4: start_agent(wait=true) fallback merges wait.updates and isError shows failure card!
  api.ingestToolResult({
    structuredContent: {
      invocation_id: 'inv-sync-1',
      status: 'running',
      wait: {
        all_finished: true,
        updates: [{ invocation_id: 'inv-sync-1', status: 'succeeded', elapsed_ms: 4200 }],
      },
    },
  });
  assert.equal(api.getApp().card.status, 'done');
  assert.equal(api.getApp().card.elapsed_ms, 4200);
  assert.equal(api.getApp().card.workers[0].status, 'done');

  api.ingestToolResult({
    isError: true,
    content: [{ type: 'text', text: 'Error executing tool start_agent: Invalid cwd' }],
  });
  assert.equal(api.getApp().card.status, 'failed');
  assert.equal(api.getApp().card.terminal, true);
  assert.ok(shadow.innerHTML.includes('Invalid cwd'));

  // R4 & R6: wait=true with unfinished active workers shows static snapshot notice (not frozen running);
  // isError with private account/provider names masks them from default banner!
  api.ingestToolResult({
    structuredContent: {
      invocation_id: 'inv-sync-2',
      status: 'running',
      wait: {
        all_finished: false,
        updates: [{ invocation_id: 'inv-sync-2', status: 'running', elapsed_ms: 270000 }],
      },
    },
  });
  assert.equal(api.getApp().card.status, 'disconnected');
  assert.equal(api.getApp().card.terminal, true);
  assert.ok(shadow.innerHTML.includes('静态快照'));

  api.ingestToolResult({
    isError: true,
    content: [{ type: 'text', text: "Account 'alice-private' is not registered for claude" }],
  });
  assert.equal(api.getApp().card.status, 'failed');
  assert.ok(!shadow.innerHTML.includes('alice-private'));
  assert.ok(!shadow.innerHTML.includes('claude'));

  // 4g. V7: openai:set_globals theme toggle must NOT regress terminal card back to running!
  api.applyCardSnapshot({ ...sampleCard, status: 'done', terminal: true, active_count: 0, done_count: 2, waiting: [] }, false);
  sandbox.openai = {
    theme: 'dark',
    toolResponseMetadata: { agnRunCard: sampleCard, agnRunCardSessionId: 'sess-1' },
  };
  api.getApp().hydratedOpenAiToken = sampleCard.token;
  dispatchWin('openai:set_globals', {});
  assert.equal(api.getApp().theme, 'dark');
  assert.equal(api.getApp().card.status, 'done');
  assert.equal(api.getApp().pollTimer, null);

  // 4h. V8: postMessage from untrusted ev.source must be ignored; parent tool-cancelled stops timers permanently!
  dispatchWin('message', {
    source: { evil: true },
    data: { jsonrpc: '2.0', method: 'ui/notifications/tool-input', params: { arguments: { manager_session_id: 'evil-sess' } } },
  });
  assert.equal(api.getApp().sessionId, 'sess-1');
  dispatchWin('message', {
    source: sandbox.parent,
    data: { jsonrpc: '2.0', method: 'ui/notifications/tool-cancelled', params: {} },
  });
  assert.equal(api.getApp().cancelledByHost, true);
  assert.equal(api.getApp().pollTimer, null);
  api.applyCardSnapshot(sampleCard, true);
  assert.equal(api.getApp().pollTimer, null, 'late snapshot after tool-cancelled must not restart timers');
  api.getApp().cancelledByHost = false;

  // 5. Disconnected / server restart banner
  api.applyCardSnapshot({
    ...sampleCard,
    status: 'disconnected',
    terminal: true,
    message: 'AgentNave 服务已重启',
    workers: [],
    waiting: [],
    actions: { can_cancel: false },
  }, false);
  assert.ok(shadow.innerHTML.includes('AgentNave 服务已重启'));
  assert.equal(api.getApp().pollTimer, null);
  api.stopTimers();
  console.log('UI_TESTS_PASSED');
})().catch((e) => { console.error(e); process.exit(1); });
"""

    completed = subprocess.run(
        [node, "-e", script, str(html_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr
    assert "UI_TESTS_PASSED" in completed.stdout


def test_run_card_html_keeps_the_office_tokens_and_loads_nothing() -> None:
    """The card cannot load the tray's stylesheet, so its copy of the tokens must not drift."""
    root = Path(__file__).resolve().parents[1]
    html = (root / "src" / "agentnave" / "run_card.html").read_text(encoding="utf-8")
    theme = (root / "apps" / "tray" / "ui" / "theme.css").read_text(encoding="utf-8")

    def tokens(css: str, selector: str) -> dict[str, str]:
        block = css.split(f"\n{selector} {{", 1)[1].split("\n}", 1)[0]
        return dict(re.findall(r"^ +(--[\w-]+): ([^;]+);", block, re.M))

    card_light = tokens(html, ":root")
    card_dark = tokens(html, ':root[data-theme="dark"]')
    tray_dark = tokens(theme, ":root")
    tray_light = tray_dark | tokens(theme, ':root[data-theme="light"]')
    assert card_light == {name: tray_light[name] for name in card_light}
    assert card_dark == {name: tray_dark[name] for name in card_dark}

    # Sizes, weights and colours come from those tokens only.
    styles = html.replace(html.split("<style>", 1)[1].split("*,\n", 1)[0], "")
    assert not re.search(r"font-size: *\d|font-weight: *\d", styles)
    assert "disconnected: 'off'" in html
    # Nothing is fetched: the resource's CSP allows no origin at all.
    assert not re.search(r"https?://|url\(|@import|<link|<img|src=", html)


# 6. Targeted regressions for review findings (M1, M3, M5, V1, V2, V6, S1, S2, U1)


def test_prompt_formatting_preserves_full_permission_and_exact_question_keys_or_blocks() -> None:
    from agentnave.core import InvocationManager
    from agentnave.native_prompts import NativePrompt, validate_answer

    mgr = InvocationManager()
    long_cmd = "echo start\n" + ("--flag=1234567890 " * 25) + "\n&& rm -rf /tmp/danger"
    assert len(long_cmd) > 400
    perm = NativePrompt("a" * 32, "permission", "Bash", long_cmd)
    formatted = mcp_run_card._format_prompt_summary(mgr, "no-such-inv", perm)  # pyright: ignore[reportPrivateUsage]
    assert "rm -rf /tmp/danger" in formatted["detail"]
    assert "\n" in formatted["detail"]
    assert formatted["detail_truncated"] is False

    huge_perm = NativePrompt("b" * 32, "permission", "Bash", "x" * 4500)
    formatted_huge = mcp_run_card._format_prompt_summary(mgr, "no-such-inv", huge_perm)  # pyright: ignore[reportPrivateUsage]
    assert formatted_huge["detail_truncated"] is True

    # Multi-line + multiSelect question preserves verbatim answer_key and validates cleanly.
    q_text = "请选择部署环境：\n（可多选）"
    q_prompt = NativePrompt(
        "c" * 32,
        "question",
        "AskUserQuestion",
        "",
        questions=[
            {
                "question": q_text,
                "multiSelect": True,
                "options": [{"label": "预发"}, {"label": "生产"}],
            }
        ],
    )
    q_summary = mcp_run_card._format_prompt_summary(mgr, "no-such-inv", q_prompt)  # pyright: ignore[reportPrivateUsage]
    assert q_summary["can_reply_prompt"] is True
    q0 = q_summary["questions"][0]
    assert q0["answer_key"] == q_text
    assert q0["multi_select"] is True
    validate_answer(q_prompt, None, None, {q0["answer_key"]: "预发, 生产"})

    # >4 questions or secret-redacted question must set can_reply_prompt=False!
    too_many = NativePrompt(
        "d" * 32,
        "question",
        "AskUserQuestion",
        "",
        questions=[{"question": f"Q{i}", "options": [{"label": "Y"}]} for i in range(5)],
    )
    assert (
        mcp_run_card._format_prompt_summary(mgr, "no-such-inv", too_many)["can_reply_prompt"]  # pyright: ignore[reportPrivateUsage]
        is False
    )

    secret_q = NativePrompt(
        "e" * 32,
        "question",
        "AskUserQuestion",
        "",
        questions=[{"question": "Confirm sk-secret9999999999999999?", "options": []}],
    )
    assert (
        mcp_run_card._format_prompt_summary(mgr, "no-such-inv", secret_q)["can_reply_prompt"]  # pyright: ignore[reportPrivateUsage]
        is False
    )

    # R5: multiSelect option containing a comma must block card reply (prevents agy comma-split cancel).
    comma_multi = NativePrompt(
        "f" * 32,
        "question",
        "AskUserQuestion",
        "",
        questions=[
            {
                "question": "Pick modes",
                "multiSelect": True,
                "options": [{"label": "Yes, all"}, {"label": "No"}],
            }
        ],
    )
    comma_summary = mcp_run_card._format_prompt_summary(mgr, "no-such-inv", comma_multi)  # pyright: ignore[reportPrivateUsage]
    assert comma_summary["can_reply_prompt"] is False
    assert "逗号" in comma_summary["reply_blocked_reason"]

    # R6: frozen/cooldown precedence before account, and generic fallback without leaking provider slug.
    frozen_msg = mcp_run_card._summarize_not_started_error(  # pyright: ignore[reportPrivateUsage]
        "invalid_request", "codex CLI (all accounts) is frozen by the user"
    )
    assert "冷却" in frozen_msg or "配额" in frozen_msg
    assert "codex" not in frozen_msg.lower()
    fast_msg = mcp_run_card._summarize_not_started_error(  # pyright: ignore[reportPrivateUsage]
        "invalid_request", "codex has no fast option"
    )
    assert "codex" not in fast_msg.lower()


def test_path_redaction_tool_sanitization_token_budget_and_partial_disconnect() -> None:
    from agentnave.core import InvocationManager

    mgr = InvocationManager()
    cleaned = mcp_run_card._clean_text(  # pyright: ignore[reportPrivateUsage]
        mgr,
        None,
        "failed in /Users/alice/.agentnave-accounts/claude/work and /Users/alice/repo/secret.py",
    )
    assert "/Users/alice" not in cleaned
    assert ".agentnave-accounts" not in cleaned
    assert "[账号目录]" in cleaned

    # U1: _describe_doing sanitizes tool name secrets.
    doing = mcp_run_card._describe_doing(  # pyright: ignore[reportPrivateUsage]
        mgr, "no-inv", None, "tool", "shell:sk-leak12345678901234567890"
    )
    assert "sk-leak12345678901234567890" not in doing
    for state, words in (
        ("waiting for shared launch gate", "等待启动"),
        ("thinking", "思考中"),
        ("writing", "正在输出"),
        ("retrying", "重试中"),
        ("tool:read_file", "read_file"),
        ("tool:", "使用工具中"),
        (None, "正在处理"),
    ):
        said = mcp_run_card._describe_doing(mgr, "no-inv", state, None, None)  # pyright: ignore[reportPrivateUsage]
        assert said == words

    # S2/U2: 8-item not_started batch with long Chinese errors stays well under 8192-char token limit.
    long_zh = "账号配置错误或运行环境异常导致的超长中文提示信息" * 20
    entries = [
        mcp_run_card._token_entry_from_item(  # pyright: ignore[reportPrivateUsage]
            cast(
                Any,
                {
                    "status": "not_started",
                    "reason": "invalid_request",
                    "error": {"code": "invalid_request", "message": long_zh},
                    "provider": "claude",
                },
            ),
            idx,
            f"超长中文角色名称测试条目{idx}",
        )
        for idx in range(8)
    ]
    token = mcp_run_card._sign_token(  # pyright: ignore[reportPrivateUsage]
        {
            "v": 1,
            "b": mcp_run_card._BOOT_ID,  # pyright: ignore[reportPrivateUsage]
            "w": "ws-test",
            "t": "超长批量任务标题" * 4,
            "s": 1700000000000,
            "e": True,
            "i": entries,
        }
    )
    assert len(token) <= 6000

    # S1: partial missing live worker emits disconnected placeholder instead of falsely marking done.
    summary = mcp_run_card._summarize_card(  # pyright: ignore[reportPrivateUsage]
        token=token,
        title="混批",
        started_ms=1700000000000,
        workers=[
            {"status": "done", "elapsed_ms": 1000, "can_cancel": False},
            mcp_run_card._build_disconnected_worker(1, "失效成员"),  # pyright: ignore[reportPrivateUsage]
        ],
        waiting=[],
        last_end_ms=4000,
    )
    assert len(summary["workers"]) == 2
    # A turn that began late still counts to its end in the batch's time.
    assert summary["elapsed_ms"] == 4000
    assert summary["status"] == "disconnected"
    assert summary["terminal"] is True


def test_run_card_follows_continuation_non_destructively(tmp_path: Path) -> None:
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager

    mgr = InvocationManager()
    convs = Conversations(mgr, tmp_path)
    convs.collab.continuations["inv-old"] = {"next_invocation_id": "inv-new", "source": "queue"}
    convs.collab._continuation_links["inv-old"] = "inv-new"  # pyright: ignore[reportPrivateUsage]
    owners: dict[str, str | None] = {"inv-old": "ws-1", "inv-new": "ws-1", "inv-other": "ws-2"}
    followed, transitioning = mcp_run_card._resolve_followed_invocation_id(  # pyright: ignore[reportPrivateUsage]
        convs, "inv-old", owners, "ws-1"
    )
    assert followed == "inv-new"
    assert transitioning is False
    # Must NOT consume collab.continuations (wait() still needs it)!
    assert "inv-old" in convs.collab.continuations
    # R1: Even AFTER supervisor wait() pops collab.continuations, card STILL follows inv-old -> inv-new!
    convs.collab.continuations.pop("inv-old")
    followed_after_wait, _ = mcp_run_card._resolve_followed_invocation_id(  # pyright: ignore[reportPrivateUsage]
        convs, "inv-old", owners, "ws-1"
    )
    assert followed_after_wait == "inv-new"
    # R1/F2: Queue transition gap is detected as continuing so card never prematurely freezes as done!
    convs.collab.queue.mark_transitioning("inv-new")
    _, in_gap = mcp_run_card._resolve_followed_invocation_id(  # pyright: ignore[reportPrivateUsage]
        convs, "inv-old", owners, "ws-1"
    )
    assert in_gap is True
    convs.collab.queue.clear_transitioning("inv-new")
    # Forget cleanup removes finished continuation links cleanly.
    convs.collab.forget_continuation_link("inv-new")
    assert "inv-old" not in convs.collab._continuation_links  # pyright: ignore[reportPrivateUsage]
    # Cross-workspace continuation must NOT be followed!
    convs.collab.continuations["inv-old"] = {"next_invocation_id": "inv-other", "source": "queue"}
    blocked_follow, _ = mcp_run_card._resolve_followed_invocation_id(  # pyright: ignore[reportPrivateUsage]
        convs, "inv-old", owners, "ws-1"
    )
    assert blocked_follow == "inv-old"


def test_worker_ask_keeps_repo_paths_and_blocks_account_dirs_or_truncation(
    tmp_path: Path,
) -> None:
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager

    mgr = InvocationManager()
    convs = Conversations(mgr, tmp_path)
    # Normal repo paths stay intact so the user sees exact delete/edit targets before replying!
    items = mcp_run_card._collect_waiting_items(  # pyright: ignore[reportPrivateUsage]
        mgr,
        convs,
        "inv-ask-1",
        worker_label="Opus",
        role="清理",
        prompts=[],
        asks=[
            {
                "ask_id": "ask-repo",
                "question": "可以删除 /Users/tim/Code/app/build 还是 /Users/tim/Code/app/src？",
                "context": "目标目录：\n/Users/tim/Code/app/build",
            }
        ],
        session_bound=True,
        has_explicit_session=True,
    )
    assert len(items) == 1
    assert items[0]["can_reply"] is True
    assert "/Users/tim/Code/app/build" in items[0]["modal_question"]
    assert "/Users/tim/Code/app/src" in items[0]["modal_question"]
    assert "/Users/tim/Code/app/build" in items[0]["context"]

    # Account directory path or >4000-char question/context blocks card reply!
    acct_items = mcp_run_card._collect_waiting_items(  # pyright: ignore[reportPrivateUsage]
        mgr,
        convs,
        "inv-ask-2",
        worker_label="Opus",
        role="检查",
        prompts=[],
        asks=[
            {
                "ask_id": "ask-acct",
                "question": "是否修改 /Users/tim/.agentnave-accounts/claude/work/config？",
                "context": "",
            }
        ],
        session_bound=True,
        has_explicit_session=True,
    )
    assert acct_items[0]["can_reply"] is False
    assert ".agentnave-accounts" not in acct_items[0]["modal_question"]

    long_items = mcp_run_card._collect_waiting_items(  # pyright: ignore[reportPrivateUsage]
        mgr,
        convs,
        "inv-ask-3",
        worker_label="Opus",
        role="检查",
        prompts=[],
        asks=[{"ask_id": "ask-long", "question": "长问题" * 2000, "context": ""}],
        session_bound=True,
        has_explicit_session=True,
    )
    assert long_items[0]["can_reply"] is False


@pytest.mark.asyncio
async def test_card_cancel_preserves_voided_queue_for_supervisor_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work = tmp_path / "repo"
    work.mkdir()
    gate = tmp_path / "queue.gate"
    fake_claude = _write_fake_claude_cli(tmp_path, _FAKE_CLAUDE_BATCH)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOLD_GATE", str(gate))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    def _claude_exe(_self: ClaudeAdapter) -> str:
        return str(fake_claude)

    def _is_installed(_self: AdapterHooks) -> bool:
        return True

    def _no_tui(_self: ClaudeAdapter, _req: InvocationRequest) -> bool:
        return False

    def _print_prepare(_self: ClaudeAdapter, req: InvocationRequest) -> Any:
        from agentnave.adapters.base import PreparedCommand

        return PreparedCommand((str(fake_claude),), req.cwd, req.prompt.encode("utf-8"))

    monkeypatch.setattr(ClaudeAdapter, "executable_path", _claude_exe)
    monkeypatch.setattr(AdapterHooks, "is_installed", _is_installed)
    monkeypatch.setattr(ClaudeAdapter, "_use_tui", _no_tui, raising=False)
    monkeypatch.setattr(ClaudeAdapter, "prepare", _print_prepare)

    async with Client(mcp_server.mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"provider": "claude", "role": "排队测试", "prompt": "HOLD_ME"}],
                "cwd": str(work),
                "manager_session_id": "boss-void-1",
                "wait": False,
            },
        )
        assert not started.is_error
        inv_id = str(_as_dict(started.structured_content)["invocation_id"])
        token = str(_as_dict(_as_dict(started.meta)["agnRunCard"])["token"])

        queued = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": inv_id,
                "mode": "queue",
                "message": "下一轮补充要求",
                "manager_session_id": "boss-void-1",
            },
        )
        assert not queued.is_error

        # Card cancel must NOT consume voided_queue!
        cancelled = await client.call_tool(
            "cancel",
            {"id": inv_id, "card_token": token, "manager_session_id": "boss-void-1"},
        )
        assert not cancelled.is_error
        cancel_inv = _as_dict(_as_dict(cancelled.structured_content)["invocation"])
        assert "voided_queue" not in cancel_inv

        # Supervisor's subsequent wait() MUST receive BOTH cancelled status AND voided_queue!
        waited = _as_dict(
            (
                await client.call_tool(
                    "wait", {"wait_seconds": 0, "manager_session_id": "boss-void-1"}
                )
            ).structured_content
        )
        updates = _as_list(waited["updates"])
        matched = [u for u in updates if u.get("invocation_id") == inv_id]
        assert len(matched) == 1
        assert matched[0]["status"] == "cancelled"
        assert _as_list(matched[0].get("voided_queue"))
