"""End-to-end MCP tests for start_bot, Bot rooms, and Bot memory operations (ADR-0144)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.client import Client

from agentnave import mcp_runtime, t3
from agentnave.adapters.base import AdapterHooks
from agentnave.bot_memory import list_log_facts
from agentnave.bot_projects import Observation, read_project_observations, resolve_project
from agentnave.bots import read_bots
from agentnave.core import TASK_SEPARATOR
from agentnave.db import Database
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.native_sessions import boss_key
from agentnave.retention import cleanup as cleanup_expired
from agentnave.store import Conversation, EntryRecord
from agentnave.t3 import reset_t3_mode_cache


def _payload(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value)


def _install_bot_fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install a fake claude executable that echoes env/context probes and delivery headers."""
    trace_file = tmp_path / "invocations.jsonl"
    script = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, subprocess, sys, time\n"
        "prompt = sys.stdin.buffer.read().decode()\n"
        f"assert {TASK_SEPARATOR!r} in prompt and not prompt.startswith({TASK_SEPARATOR!r})\n"
        f"task, head = prompt.split({TASK_SEPARATOR!r}, 1)\n"
        "argv = sys.argv[1:]\n"
        "resume = next((a.split('=', 1)[1] for a in argv if a.startswith('--resume=')), None)\n"
        "# A resumed session already holds its bot context, so the service may leave it out.\n"
        "alpha = 'ALPHA_PERSONA' in head or resume == 'sess-alpha'\n"
        "beta = 'BETA_PERSONA' in head or resume == 'sess-beta'\n"
        "rec = {\n"
        "    'config_dir': os.environ.get('CLAUDE_CONFIG_DIR'),\n"
        "    'tray_private_env': os.environ.get('AGENTNAVE_TRAY_PRIVATE_CLIENT'),\n"
        "    'has_worker_url': bool(os.environ.get('AGENTNAVE_WORKER_ENDPOINT')),\n"
        "    'cwd': os.getcwd(),\n"
        "    'has_bot_materials': '<bot_materials>' in head,\n"
        "    'head': head,\n"
        "    'task': task,\n"
        "    'argv': sys.argv[1:],\n"
        "}\n"
        f"with open({str(trace_file)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(rec, ensure_ascii=False) + '\\n')\n"
        "if 'SLOW_WRITE' in task:\n"
        "    time.sleep(0.8)\n"
        "if 'FAIL_NOW' in task:\n"
        "    print(json.dumps({'type': 'result', 'result': '## Summary\\n记忆：失败不应写入', "
        "'session_id': 'sess-fail', 'num_turns': 1, 'is_error': True}))\n"
        "    sys.exit(1)\n"
        "if 'SAY_PASS_IF_BETA' in task and beta:\n"
        "    reply = '[PASS]'\n"
        "elif task.splitlines()[-1].startswith('FETCH_REFS '):\n"
        "    responses = []\n"
        "    for ref in task.splitlines()[-1].split()[1:]:\n"
        "        proc = subprocess.run(\n"
        "            [sys.executable, '-m', 'agentnave.collab.worker_cli', 'fetch-ref', ref],\n"
        "            capture_output=True, encoding='utf-8', check=False,\n"
        "        )\n"
        "        responses.append(json.loads(proc.stdout))\n"
        "    reply = json.dumps(responses)\n"
        "elif 'RECALL_IN_ROOM' in task:\n"
        "    proc = subprocess.run(\n"
        "        [sys.executable, '-m', 'agentnave.collab.worker_cli', 'recall-memory', '--query', 'uv'],\n"
        "        capture_output=True, text=True, encoding='utf-8', errors='replace',\n"
        "        env={**os.environ, 'PYTHONUTF8': '1'}, check=False,\n"
        "    )\n"
        "    reply = f'RECALL:{proc.returncode}:{proc.stdout.strip()}:{proc.stderr.strip()}'\n"
        "elif 'WRITE_MEMORIES' in task:\n"
        "    reply = (\n"
        "        '## Summary\\n'\n"
        "        '结论：已完成调研。\\n'\n"
        "        '记忆：\\n'\n"
        "        '- 项目默认使用 uv 管理环境\\n'\n"
        "        '- [全局][档案] 用户偏好中文短句汇报\\n'\n"
        "        '- [全局] 用户每周五看周报\\n'\n"
        "        '- 禁止存密码 api_key=sk-supersecret12345678\\n'\n"
        "    )\n"
        "elif '<memory_import_instructions>' in task and 'IMPORT_UNTAGGED' in task:\n"
        "    reply = '## Summary\\n记忆：未带全局标签的导入条目\\n'\n"
        "elif '<memory_import_instructions>' in task:\n"
        "    reply = (\n"
        "        '## Summary\\n'\n"
        "        '记忆[全局][档案]：导入规则：回复先给结论\\n'\n"
        "        '记忆[全局][日志]：2026-11-01 开始维护 AgentNave\\n'\n"
        "    )\n"
        "elif '整理 bot 的长期记忆' in task:\n"
        "    reply = '## Summary\\n记忆：Dream 不应自动写日志\\n'\n"
        "else:\n"
        "    reply = f'OK:{task.splitlines()[-1]}'\n"
        "sess = 'sess-alpha' if alpha else 'sess-beta'\n"
        "print(json.dumps({'type': 'result', 'result': reply, 'session_id': sess, "
        "'num_turns': 1, 'is_error': False}))\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "claude.cmd").write_text(
            f'@"{sys.executable}" -X utf8 "%~dp0claude.py" %*\n', encoding="utf-8"
        )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    def _installed(_self: object) -> bool:
        return True

    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)
    return trace_file


def _git_init(work_dir: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=work_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=work_dir, check=True)
    (work_dir / "a.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=work_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=work_dir, check=True, capture_output=True)


def _project_facts(bots_root: Path, bot_id: str, work_dir: Path) -> list[Observation]:
    """Observations a v3 specialist recorded for the project work_dir belongs to."""
    scope = resolve_project(work_dir)
    assert scope is not None
    document = read_bots(bots_root.parent / "data")
    assert document is not None
    bot = next(item for item in document.bots if item.id == bot_id)
    return read_project_observations(bot, scope.key)


def _setup_bots_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    clean_account: bool = True,
    with_rooms: bool = True,
    bots_version: int = 1,
) -> tuple[Path, Path, Path, Path]:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    reset_t3_mode_cache()

    clean_dir = tmp_path / "clean-claude"
    clean_dir.mkdir()
    account_entry: dict[str, Any] = {
        "id": "claude-clean",
        "provider": "claude",
        "label": "个人",
        "dir": str(clean_dir),
        "managed": True,
    }
    if clean_account:
        account_entry["kind"] = "clean"
    (data_dir / "accounts.json").write_text(
        json.dumps({"version": 1, "accounts": [account_entry]}),
        encoding="utf-8",
    )

    bots_root = tmp_path / ".agentnave-bots"
    alpha_dir = bots_root / "alpha"
    beta_dir = bots_root / "beta"
    alpha_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    # A general memory page every Bot can recall (ADR-0152); runs never carry it.
    memory = tmp_path / ".agentnave-memory"
    memory.mkdir()
    (memory / "life.md").write_text("- [stated] 用户每周五看周报 [2026-12-01]\n", encoding="utf-8")
    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "memory": {"apps": {"claude": True}}}), encoding="utf-8"
    )
    (alpha_dir / "CLAUDE.md").write_text("ALPHA_PERSONA: 专注架构设计。", encoding="utf-8")
    (beta_dir / "CLAUDE.md").write_text("BETA_PERSONA: 专注运营文案。", encoding="utf-8")
    (alpha_dir / "PROFILE.md").write_text("- 输出先给结论\n", encoding="utf-8")

    bots_doc: dict[str, Any] = {
        "version": bots_version,
        **({"root": str(bots_root)} if bots_version >= 3 else {}),
        "bots": [
            {
                "id": "alpha",
                "name": "架构师",
                "description": "负责架构与代码方案",
                "provider": "claude",
                "account": "claude-clean",
                "model": "claude-opus-5-5",
                "effort": "high",
                "references": ["/tmp/spec.md"],
            },
            {
                "id": "beta",
                "name": "运营",
                "description": "负责产品定位与文案",
                "provider": "claude",
                "account": "claude-clean",
                "model": "claude-sonnet-4-6",
            },
        ],
    }
    (data_dir / "bots.json").write_text(json.dumps(bots_doc), encoding="utf-8")

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    if with_rooms:
        rooms_doc = {
            "version": 1,
            "rooms": [
                {
                    "id": "dm-alpha",
                    "kind": "direct",
                    "title": "单聊架构师",
                    "bots": ["alpha"],
                    "cwd": str(work_dir),
                },
                {
                    "id": "team-room",
                    "kind": "group",
                    "title": "产品研发群",
                    "bots": ["alpha", "beta"],
                    "lead_bot": "alpha",
                    "cwd": str(work_dir),
                },
                {
                    "id": "no-lead-room",
                    "kind": "group",
                    "title": "无主管群",
                    "bots": ["alpha", "beta"],
                    "cwd": str(work_dir),
                },
            ],
        }
        (data_dir / "bot-rooms.json").write_text(json.dumps(rooms_doc), encoding="utf-8")
    return data_dir, bots_root, clean_dir, work_dir


def _move_memory_root(data: Path, root: Path) -> None:
    """Point settings.json at another memory root, as the App does after moving it."""
    path = data / "settings.json"
    settings: dict[str, Any] = (
        json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"version": 1}
    )
    settings["memory"] = {"root": str(root)}
    path.write_text(json.dumps(settings), encoding="utf-8")


@pytest.mark.asyncio
async def test_start_bot_conditional_discovery_and_t3_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "empty-data"
    data_dir.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    reset_t3_mode_cache()

    async with Client(mcp) as client:
        no_bots = await client.list_tools()
        names_empty = [tool.name for tool in no_bots.tools]
        assert "start_bot" not in names_empty
        assert "run_bot_room" not in names_empty
        assert "bot_memory_action" not in names_empty

    # Corrupted bots.json must not break discovery, while calling start_bot still fails clearly.
    (data_dir / "bots.json").write_text("{broken json", encoding="utf-8")
    (data_dir / "settings.json").write_text('{"version":1,"extensions":{"specialists":true}}')
    async with Client(mcp) as client:
        broken_list = await client.list_tools()
        assert "start_bot" not in [tool.name for tool in broken_list.tools]
        err = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "hi",
                "cwd": str(tmp_path),
                "manager_session_id": "boss-1",
            },
        )
        assert err.is_error
        member_res = await client.call_tool("list_members", {})
        assert not member_res.is_error
        member_payload = _payload(member_res.structured_content)
        assert member_payload.get("bots", []) == []
        assert member_payload["bots_error"]

    # Valid bots.json publishes start_bot with dynamic enum/description and populates list_members.
    data_dir, _, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    async with Client(mcp) as client:
        with_bots = await client.list_tools()
        tools = {tool.name: tool for tool in with_bots.tools}
        assert "start_bot" in tools
        assert "run_bot_room" not in tools
        assert "bot_memory_action" not in tools
        schema = tools["start_bot"].input_schema
        assert schema["additionalProperties"] is False
        props = _payload(schema["properties"])
        assert set(props) == {
            "bot",
            "prompt",
            "cwd",
            "title",
            "session_id",
            "forward",
            "forward_mode",
            "access",
            "wait",
            "manager_session_id",
            "manager_model",
        }
        bot_schema = _payload(props["bot"])
        assert "enum" not in bot_schema
        assert "alpha" in str(bot_schema["description"])
        assert "beta" in str(bot_schema["description"])
        assert "架构师" in str(bot_schema["description"])
        assert "wait message_id" in props["forward"]["description"]
        assert [branch["type"] for branch in props["forward"]["items"]["anyOf"]] == [
            "string",
            "object",
        ]
        assert props["forward_mode"]["enum"] == ["auto", "inline", "attach"]
        assert props["forward_mode"]["default"] == "auto"
        schema_bytes = len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode())
        assert schema_bytes < 5000, schema_bytes

        members_res = await client.call_tool("list_members", {})
        members_data = _payload(members_res.structured_content)
        assert [item["id"] for item in members_data["bots"]] == ["alpha", "beta"]

    # T3 main vs child thread: identical list_tools projection, start_bot published, child refused.
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    (data_dir / "t3-seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "enabled": True,
                "random_candidates": False,
                "bosses": ["claude"],
                "seats": [
                    {
                        "id": "s-exp",
                        "kind": "explorer",
                        "role": "通用探索",
                        "description": "读代码",
                        "access": "read",
                        "difficulty": "easy",
                        "candidates": [
                            {"instance": "codex", "model": "gpt-6.2-sol", "options": []}
                        ],
                    }
                ],
                "review": {},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main:123")

    def _no_second_claude(*_args: object) -> bool:
        return False

    monkeypatch.setattr("agentnave.t3._has_second_claude_ancestor", _no_second_claude)
    reset_t3_mode_cache()
    async with Client(mcp) as client:
        main_tools = await client.list_tools()
        main_names = [tool.name for tool in main_tools.tools]
        assert "start_agent" not in main_names
        assert "start_bot" in main_names
        send_tool = next(t for t in main_tools.tools if t.name == "send_to_agent")
        assert "only to a running Bot" in (send_tool.description or "")
        t3_members = _payload((await client.call_tool("list_members", {})).structured_content)
        assert [item["id"] for item in t3_members["bots"]] == ["alpha", "beta"]
        t3_bot_res = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "SLOW_WRITE t3 main dispatch",
                "cwd": str(work_dir),
                "manager_session_id": "t3-main-1",
            },
        )
        assert not t3_bot_res.is_error
        receipt = _payload(t3_bot_res.structured_content)
        assert receipt["bot"] == "alpha" and receipt["supports_steer"] is False
        invocation_id = receipt["invocation_id"]
        send_args = {
            "invocation_id": invocation_id,
            "mode": "queue",
            "message": "SLOW_WRITE follow-up",
        }
        refused = await client.call_tool(
            "send_to_agent", {**send_args, "manager_session_id": "other-t3-workspace"}
        )
        assert refused.is_error
        sent = await client.call_tool(
            "send_to_agent", {**send_args, "manager_session_id": "t3-main-1"}
        )
        assert (
            not sent.is_error and _payload(sent.structured_content)["takes_effect"] == "next_turn"
        )
        done = await client.call_tool(
            "wait", {"ids": [invocation_id], "manager_session_id": "t3-main-1"}
        )
        update = _payload(done.structured_content)["updates"][0]
        continuation_id = update["queued_continuation"]["next_invocation_id"]
        continued = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": continuation_id,
                "mode": "cancel_queue",
                "manager_session_id": "t3-main-1",
            },
        )
        assert not continued.is_error, continued.content
        await client.call_tool(
            "wait", {"ids": [continuation_id], "manager_session_id": "t3-main-1"}
        )
        forward_args = {
            "bot": "beta",
            "prompt": "Use the result",
            "cwd": str(work_dir),
            "manager_session_id": "t3-main-1",
            "forward": [update["message_id"]],
            "wait": True,
        }
        forwarded = await client.call_tool("start_bot", forward_args)
        assert not forwarded.is_error, forwarded.content
        assert _payload(forwarded.structured_content)["wait"]["updates"][0]["status"] == "succeeded"
        trace = json.loads(trace_file.read_text(encoding="utf-8").splitlines()[-1])
        assert "OK:SLOW_WRITE t3 main dispatch" in trace["head"]

    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:abc")
    reset_t3_mode_cache()
    async with Client(mcp) as client:
        child_tools = await client.list_tools()
        assert [t.model_dump_json() for t in child_tools.tools] == [
            t.model_dump_json() for t in main_tools.tools
        ]
        # Under active T3 orchestration (ADR-0161), delegated child may start a leaf specialist
        # in its own T3CODE_THREAD_ID-pinned workspace; spoofing parent's manager_session_id to
        # forward parent messages, steer/queue, or cancel parent's bot queue is refused.
        child_bot = await client.call_tool(
            "start_bot",
            {
                "bot": "beta",
                "prompt": "Child specialist leaf work",
                "cwd": str(work_dir),
                "manager_session_id": "t3-child-1",
                "wait": True,
            },
        )
        assert not child_bot.is_error, child_bot.content
        assert _payload(child_bot.structured_content)["wait"]["updates"][0]["status"] == "succeeded"

        spoofed_forward = await client.call_tool("start_bot", forward_args)
        assert spoofed_forward.is_error

        for refused_tool, args in (
            (
                "send_to_agent",
                {
                    "invocation_id": invocation_id,
                    "mode": "queue",
                    "message": "not allowed",
                    "manager_session_id": "t3-main-1",
                },
            ),
            (
                "send_to_agent",
                {
                    "invocation_id": invocation_id,
                    "mode": "steer",
                    "message": "not allowed",
                    "manager_session_id": "t3-main-1",
                },
            ),
            (
                "bot_memory_action",
                {"action": "overview", "bot": "alpha"},
            ),
        ):
            refused = await client.call_tool(refused_tool, args)
            assert refused.is_error
            assert (
                "child thread" in str(refused.content).lower()
                or "delegated" in str(refused.content).lower()
            )
        cross_cancel = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": invocation_id,
                "mode": "cancel_queue",
                "manager_session_id": "t3-main-1",
            },
        )
        assert cross_cancel.is_error
        gone_room = await client.call_tool(
            "run_bot_room",
            {"room_id": "dm-alpha", "prompt": "hi", "manager_session_id": "s"},
        )
        assert gone_room.is_error and "unknown tool" in str(gone_room.content).lower()


@pytest.mark.asyncio
async def test_turning_specialists_off_only_settles_running_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, _, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    settings = data_dir / "settings.json"
    document = json.loads(settings.read_text(encoding="utf-8"))
    base = {"cwd": str(work_dir), "manager_session_id": "boss-1"}

    def switch(**extensions: bool) -> None:
        settings.write_text(json.dumps({**document, "extensions": extensions}), encoding="utf-8")

    async with Client(mcp) as client:
        # General memory off: the specialist still runs, without the shared pages.
        switch(specialists=True, memory_dream=False)
        started = await client.call_tool(
            "start_bot", {**base, "bot": "alpha", "prompt": "RECALL_IN_ROOM", "wait": True}
        )
        [done] = _payload(started.structured_content)["wait"]["updates"]
        assert done["status"] == "succeeded" and "看周报" not in json.dumps(
            done, ensure_ascii=False
        )
        running = _payload(
            (
                await client.call_tool(
                    "start_bot", {**base, "bot": "alpha", "prompt": "SLOW_WRITE last"}
                )
            ).structured_content
        )
        target = {
            "invocation_id": running["invocation_id"],
            "manager_session_id": "boss-1",
        }
        queued = await client.call_tool(
            "send_to_agent", {**target, "mode": "queue", "message": "queued while on"}
        )
        assert not queued.is_error, queued.content
        switch(specialists=False, memory_dream=False)
        refused = await client.call_tool("start_bot", {**base, "bot": "alpha", "prompt": "new"})
        assert refused.is_error and "Extensions" in str(refused.content)
        for mode in ("queue", "steer"):
            result = await client.call_tool(
                "send_to_agent", {**target, "mode": mode, "message": "more"}
            )
            assert result.is_error and "Extensions" in str(result.content)
        received = await client.call_tool(
            "wait", {"ids": [running["invocation_id"]], "manager_session_id": "boss-1"}
        )
        [update] = _payload(received.structured_content)["updates"]
        assert update["status"] == "succeeded"
        # What was queued before the switch does not start another turn after it.
        assert "Specialists" in json.dumps(update) and "continued" not in update
        settled = await client.call_tool("send_to_agent", {**target, "mode": "cancel_queue"})
        assert not settled.is_error, settled.content
    assert len(trace_file.read_text(encoding="utf-8").splitlines()) == 2
    assert (data_dir / "bots.json").is_file()


@pytest.mark.asyncio
async def test_start_bot_runs_on_a_named_account_that_is_not_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    _, _, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch, clean_account=False)
    async with Client(mcp) as client:
        res = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "check",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-1",
            },
        )
        assert not res.is_error, res.content
        started = _payload(res.structured_content)
        assert started["account"] == "claude-clean"
        assert "account_kind" not in started
    assert trace_file.is_file()


@pytest.mark.asyncio
async def test_start_bot_forward_checks_workspace_status_and_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, _, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    monkeypatch.delenv("AGENTNAVE_HOST_SESSION_ID", raising=False)
    source_args = {"bot": "alpha", "cwd": str(work_dir), "manager_session_id": "source"}
    receiving_args = {"bot": "beta", "cwd": str(work_dir), "manager_session_id": "receiver"}
    entry = "meeting:e:0"
    detail = "MEETING EVIDENCE"

    async with Client(mcp) as client:

        async def call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            result = await client.call_tool(tool, args)
            assert not result.is_error, result.content
            return _payload(result.structured_content)

        async def reject(args: dict[str, Any], reason: str) -> None:
            result = await client.call_tool("start_bot", {"prompt": "Use results", **args})
            assert result.is_error and reason in str(result.content), result.content

        done = await call("start_bot", {**source_args, "prompt": "SOURCE RESULT", "wait": True})
        source_ref = done["wait"]["updates"][0]["message_id"]
        failed = await call("start_bot", {**source_args, "prompt": "FAIL_NOW", "wait": True})
        running = await call("start_bot", {**source_args, "prompt": "SLOW_WRITE source"})
        database = Database(data_dir)
        try:
            state, _ = database.load(failed["conversation_id"])
            failed_ref = f"{state.id}:t:{state.tasks[0].id}"
            state, _ = database.load(running["conversation_id"])
            running_ref = f"{state.id}:t:{state.tasks[0].id}"
            database.save(
                None,
                Conversation(
                    id="meeting",
                    title="Results",
                    kind="show",
                    cwd=str(work_dir),
                    manager_session=boss_key("claude", "source"),
                    entries=[
                        EntryRecord(
                            round=0, kind="host", text=f"{detail}\n" + "尾" * 16000, time="now"
                        )
                    ],
                ),
                None,
            )
        finally:
            database.close()
        await reject({**source_args, "forward": [running_ref]}, "is still running")
        await call("wait", {"ids": [running["invocation_id"]], "manager_session_id": "source"})
        await reject({**source_args, "forward": [failed_ref]}, "not a succeeded task: failed")
        await reject(
            {"bot": "beta", "cwd": str(work_dir), "forward": [source_ref]}, "manager_session_id"
        )
        await reject({**receiving_args, "forward": [source_ref]}, "not in this manager workspace")
        await reject(
            {**receiving_args, "forward": [entry], "forward_mode": "invalid"}, "forward_mode"
        )
        await reject({**receiving_args, "forward": [{"message_id": entry, "extra": True}]}, "extra")

        released = await call("handoff", {"release": True, "manager_session_id": "source"})
        await call(
            "handoff", {"workspace_id": released["workspace_id"], "manager_session_id": "receiver"}
        )
        inline = await call(
            "start_bot",
            {
                **receiving_args,
                "prompt": "Compare inline",
                "forward": [source_ref, entry],
                "forward_mode": "inline",
                "wait": True,
            },
        )
        inline_done = inline["wait"]["updates"][0]
        inline_prompt = json.loads(trace_file.read_text(encoding="utf-8").splitlines()[-1])["head"]
        assert "SOURCE RESULT" in inline_prompt
        assert "Forwarded data attachment index:" not in inline_prompt
        assert not (data_dir / "attachments" / inline["conversation_id"]).exists()

        resume_args = {
            "bot": "beta",
            "session_id": inline_done["session_id"],
            "manager_session_id": "receiver",
            "wait": True,
        }
        auto = await call(
            "start_bot", {**resume_args, "prompt": "Compare automatically", "forward": [entry]}
        )
        attachment_dir = data_dir / "attachments" / auto["conversation_id"]
        (auto_index,) = attachment_dir.glob("*/INDEX.md")
        auto_trace = json.loads(trace_file.read_text(encoding="utf-8").splitlines()[-1])
        assert "--resume=sess-beta" in auto_trace["argv"]
        assert str(auto_index) in auto_trace["head"]
        assert any(
            detail in file.read_text(encoding="utf-8") for file in auto_index.parent.glob("*.md")
        )

        sliced = await call(
            "start_bot",
            {
                **resume_args,
                "prompt": f"FETCH_REFS {entry}#L1 {entry} {source_ref}",
                "forward": [{"message_id": entry, "line_range": [1, 1]}],
                "forward_mode": "attach",
            },
        )
        attach_trace = json.loads(trace_file.read_text(encoding="utf-8").splitlines()[-1])
        (slice_index,) = set(attachment_dir.glob("*/INDEX.md")) - {auto_index}
        assert str(slice_index) in attach_trace["head"]
        assert "尾" not in "".join(
            path.read_text(encoding="utf-8") for path in slice_index.parent.glob("*.md")
        )
        fetched, widened, unrelated = json.loads(sliced["wait"]["updates"][0]["output"])
        assert fetched["ok"] is True and fetched["item"]["text"].strip() == detail
        assert widened["code"] == unrelated["code"] == "ref_not_authorized"
        assert list(work_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_start_bot_e2e_context_memory_resume_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    _, bots_root, clean_dir, work_dir = _setup_bots_fixture(tmp_path, monkeypatch, bots_version=3)
    # A Git repository: write-task auto-isolation can run and v3 experience has a project.
    _git_init(work_dir)

    async with Client(mcp) as client:
        # 1) Dispatch alpha (even though HOST is claude and EXCLUDED_PROVIDERS has claude).
        res = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "WRITE_MEMORIES",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-1",
            },
        )
        assert not res.is_error
        data = _payload(res.structured_content)
        assert data["bot"] == "alpha"
        assert data["account"] == "claude-clean"
        assert data["account_kind"] == "clean"
        waited = _payload(data["wait"])
        update = _payload(waited["updates"][0])
        assert update["status"] == "succeeded"
        assert update["bot"] == "alpha"
        warnings = update.get("warnings", [])
        assert any("sensitive" in str(w).lower() for w in warnings)

        # Verify fake CLI received clean CLAUDE_CONFIG_DIR and bot_context materials.
        traces = [
            json.loads(line)
            for line in trace_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(traces) == 1
        assert traces[0]["config_dir"] == str(clean_dir)
        assert traces[0]["has_bot_materials"] is True
        assert "ALPHA_PERSONA" in traces[0]["head"]
        # The user's shared memory sits in the account's global rules, never in the request.
        assert (
            "用户每周五看周报" not in traces[0]["head"] and "<user_memory>" not in traces[0]["head"]
        )
        assert "Don't write to user shared memory" in traces[0]["head"]
        # v3: the legacy PROFILE.md stays out of the context; it is kept for lookup only.
        assert "输出先给结论" not in traces[0]["head"]
        assert "recall-memory" in traces[0]["head"]

        # The project's observation is written at once with its source; `[全局]` lines are
        # ignored, the secret is blocked, and nothing lands in the unscoped legacy logs.
        alpha_facts = _project_facts(bots_root, "alpha", work_dir)
        assert any("uv 管理环境" in f["text"] for f in alpha_facts)
        assert all(f["source"].startswith("task:") for f in alpha_facts)
        assert not any("sk-supersecret" in f["text"] for f in alpha_facts)
        assert list_log_facts(bots_root / "alpha") == []
        assert not (tmp_path / ".agentnave-memory" / "inbox.md").exists()
        assert not (bots_root / "alpha" / "pending.json").exists()

        # 2) Failed run must never persist memory.
        fail_res = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "FAIL_NOW",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-1",
            },
        )
        assert not fail_res.is_error
        assert not any(
            "失败不应写入" in f["text"] for f in _project_facts(bots_root, "alpha", work_dir)
        )

        # 3) Same bot resumes session_id (omitting cwd); another bot on same clean account is refused.
        resume_ok = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "follow-up",
                "session_id": "sess-alpha",
                "wait": True,
                "manager_session_id": "boss-1",
            },
        )
        assert not resume_ok.is_error
        cross_bot = await client.call_tool(
            "start_bot",
            {
                "bot": "beta",
                "prompt": "hijack",
                "session_id": "sess-alpha",
                "cwd": str(work_dir),
                "manager_session_id": "boss-1",
            },
        )
        assert cross_bot.is_error
        assert "alpha" in str(cross_bot.content)

        # 4) Concurrent write tasks auto-isolate without dropping bot_context.
        w1 = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "SLOW_WRITE first",
                "cwd": str(work_dir),
                "access": "write",
                "wait": False,
                "manager_session_id": "boss-1",
            },
        )
        assert not w1.is_error
        w1_id = str(_payload(w1.structured_content)["invocation_id"])
        w2 = await client.call_tool(
            "start_bot",
            {
                "bot": "beta",
                "prompt": "second concurrent write",
                "cwd": str(work_dir),
                "access": "write",
                "wait": True,
                "manager_session_id": "boss-1",
            },
        )
        assert not w2.is_error
        w2_data = _payload(w2.structured_content)
        assert "isolation" in w2_data
        await client.call_tool("wait", {"ids": [w1_id], "manager_session_id": "boss-1"})
        all_traces = [
            json.loads(line)
            for line in trace_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        iso_trace = [t for t in all_traces if "second concurrent write" in t["task"]]
        assert len(iso_trace) == 1
        assert iso_trace[0]["has_bot_materials"] is True
        assert "BETA_PERSONA" in iso_trace[0]["head"]


@pytest.mark.asyncio
async def test_queued_continuation_preserves_bot_identity_and_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch, bots_version=3)
    _git_init(work_dir)
    (data_dir / "t3-seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "enabled": True,
                "bosses": ["codex"],
                "seats": [
                    {
                        "id": "worker-easy",
                        "kind": "worker",
                        "role": "通用实现",
                        "description": "常规代码修改",
                        "access": "write",
                        "difficulty": "easy",
                        "candidates": [{"instance": "t3-codex", "model": "gpt-5.4"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mcp_runtime, "HOST", Host(name="codex", source="env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-queue")
    t3.reset_t3_mode_cache()

    async with Client(mcp) as client:
        tools = await client.list_tools()
        send_tool = next(t for t in tools.tools if t.name == "send_to_agent")
        assert "only to a running Bot" in (send_tool.description or "")
        first = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "SLOW_WRITE first turn",
                "cwd": str(work_dir),
                "wait": False,
                "manager_session_id": "boss-queue",
            },
        )
        assert not first.is_error
        first_id = str(_payload(first.structured_content)["invocation_id"])

        queued = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": first_id,
                "mode": "queue",
                "message": "SLOW_WRITE WRITE_MEMORIES queued follow-up",
                "manager_session_id": "boss-queue",
            },
        )
        assert not queued.is_error

        w1 = _payload(
            (
                await client.call_tool(
                    "wait", {"ids": [first_id], "manager_session_id": "boss-queue"}
                )
            ).structured_content
        )
        update1 = _payload(w1["updates"][0])
        assert update1["status"] == "succeeded"
        cont = _payload(update1.get("queued_continuation"))
        next_id = str(cont["next_invocation_id"])
        accepted = await client.call_tool(
            "send_to_agent",
            {"invocation_id": next_id, "mode": "cancel_queue", "manager_session_id": "boss-queue"},
        )
        assert not accepted.is_error, accepted.content

        w2 = _payload(
            (
                await client.call_tool(
                    "wait", {"ids": [next_id], "manager_session_id": "boss-queue"}
                )
            ).structured_content
        )
        update2 = _payload(w2["updates"][0])
        assert update2["status"] == "succeeded"
        assert update2["bot"] == "alpha"

        # A queued continuation settles memories into the same project, and no global line.
        assert any("uv 管理环境" in f["text"] for f in _project_facts(bots_root, "alpha", work_dir))
        assert not (tmp_path / ".agentnave-memory" / "inbox.md").exists()

        # Subsequent beta resume of the continued session_id must still be blocked.
        hijack = await client.call_tool(
            "start_bot",
            {
                "bot": "beta",
                "prompt": "hijack after queue",
                "session_id": "sess-alpha",
                "cwd": str(work_dir),
                "manager_session_id": "boss-queue",
            },
        )
        assert hijack.is_error
        assert "alpha" in str(hijack.content)


@pytest.mark.asyncio
async def test_queued_bot_turn_uses_the_mcps_assigned_when_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, _, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)

    def assign(mcp_ids: list[str]) -> None:
        demo = {"id": "demo", "name": "Demo", "command": sys.executable, "args": ["-c", "pass"]}
        demo |= {"env": {}, "secret_env_keys": []}
        (data_dir / "library.json").write_text(
            json.dumps(
                {"version": 1, "skills": [], "mcps": [demo], "bot_mcps": {"alpha": mcp_ids}}
            ),
            encoding="utf-8",
        )

    assign(["demo"])
    async with Client(mcp) as client:

        async def call(tool: str, **arguments: Any) -> dict[str, Any]:
            result = await client.call_tool(tool, {**arguments, "manager_session_id": "boss-mcp"})
            assert not result.is_error, result.content
            return _payload(result.structured_content)

        started = await call(
            "start_bot", bot="alpha", prompt="SLOW_WRITE first", cwd=str(work_dir), wait=False
        )
        first_id = started["invocation_id"]
        await call("send_to_agent", invocation_id=first_id, mode="queue", message="second")
        assign([])  # the user takes the MCP away while the turn is queued
        [ended] = (await call("wait", ids=[first_id]))["updates"]
        await call("wait", ids=[ended["queued_continuation"]["next_invocation_id"]])
    turns = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
    assert [("--mcp-config" in turn["argv"]) for turn in turns] == [True, False]


@pytest.mark.asyncio
async def test_resumed_bot_turn_sends_its_context_only_when_new_or_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    _, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)

    def heads() -> list[str]:
        lines = trace_file.read_text(encoding="utf-8").splitlines()
        return [json.loads(line)["head"] for line in lines if line.strip()]

    async def turn(client: Client, prompt: str, session_id: str | None) -> None:
        args: dict[str, Any] = {
            "bot": "alpha",
            "prompt": prompt,
            "cwd": str(work_dir),
            "wait": True,
            "manager_session_id": "boss-dedup",
        }
        if session_id is not None:
            args["session_id"] = session_id
        result = await client.call_tool("start_bot", args)
        assert not result.is_error, result.content
        update = _payload(_payload(_payload(result.structured_content)["wait"])["updates"][0])
        assert update["status"] == "succeeded"

    async with Client(mcp) as client:
        await turn(client, "first", None)
        await turn(client, "second", "sess-alpha")
        (bots_root / "alpha" / "PROFILE.md").write_text("- 改成先列风险\n", encoding="utf-8")
        await turn(client, "third", "sess-alpha")
        await turn(client, "fourth", "sess-alpha")
    # A restarted service no longer knows what the session holds, so it sends it whole again.
    async with Client(mcp) as client:
        await turn(client, "fifth", "sess-alpha")

    first, second, third, fourth, fifth = heads()
    assert "<bot_materials>" in first and "ALPHA_PERSONA" in first
    assert first.count("worker_cli") == 1 and "- `ask " in first
    for unchanged in (second, fourth):
        assert "<bot_materials>" not in unchanged and "ALPHA_PERSONA" not in unchanged
        assert (
            "worker_cli" not in unchanged and "materials below have been updated" not in unchanged
        )
    assert third.index("materials below have been updated") < third.index("<bot_materials>")
    assert "改成先列风险" in third and "输出先给结论" not in third
    assert "<bot_materials>" in fifth and "materials below have been updated" not in fifth


@pytest.mark.asyncio
async def test_bot_context_cache_is_per_account_and_only_for_sessions_that_received_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from dataclasses import replace

    from agentnave.core import InvocationManager
    from agentnave.models import InvocationRequest, InvocationResult, InvocationStatus

    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_root, _, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch, with_rooms=False)
    accounts_path = data_root / "accounts.json"
    accounts_doc = json.loads(accounts_path.read_text(encoding="utf-8"))
    other_home = tmp_path / "clean-claude-b"
    other_home.mkdir()
    accounts_doc["accounts"].append(
        {**accounts_doc["accounts"][0], "id": "claude-clean-b", "dir": str(other_home)}
    )
    accounts_path.write_text(json.dumps(accounts_doc), encoding="utf-8")
    manager = InvocationManager()
    first = InvocationRequest(
        "claude", "first", work_dir, account="claude-clean", bot_context="ALPHA_PERSONA"
    )
    done = await manager.wait(manager.start(first))
    assert done is not None
    assert (done.status, done.session_id) == (InvocationStatus.SUCCEEDED, "sess-alpha")
    resumed = replace(first, prompt="next", session_id="sess-alpha")
    assert "ALPHA_PERSONA" not in (manager.prepare(resumed).stdin or b"").decode()
    # Another account's home may hold a session with the same native id.
    other = replace(resumed, account="claude-clean-b")
    assert "ALPHA_PERSONA" in (manager.prepare(other).stdin or b"").decode()

    # The CLI swapped in a new session on a resume that left the context out: that session
    # never received it, so the next turn on it sends it.
    script = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    script.write_text(
        script.read_text(encoding="utf-8").replace(
            "sess = 'sess-alpha' if alpha else 'sess-beta'",
            "sess = 'sess-new' if 'ROTATE' in task else ('sess-alpha' if alpha else 'sess-beta')",
        ),
        encoding="utf-8",
    )
    rotated = await manager.wait(manager.start(replace(resumed, prompt="ROTATE")))
    assert rotated is not None
    assert (rotated.status, rotated.session_id) == (InvocationStatus.SUCCEEDED, "sess-new")
    rotated_head = json.loads(trace_file.read_text(encoding="utf-8").splitlines()[-1])["head"]
    assert "ALPHA_PERSONA" not in rotated_head
    on_new = replace(resumed, session_id="sess-new")
    assert "ALPHA_PERSONA" in (manager.prepare(on_new).stdin or b"").decode()

    # Ordinary notes use the same account scope, without assuming every resume has context.
    ordinary = replace(first, prompt="检查文件", bot_context=None)
    ordinary_done = await manager.wait(manager.start(ordinary))
    assert ordinary_done is not None and ordinary_done.session_id
    again = replace(ordinary, session_id=ordinary_done.session_id)
    assert (manager.prepare(again).stdin or b"").decode() == again.prompt
    changed_role = replace(again, dispatch_role="review")
    assert "不再派发" in (manager.prepare(changed_role).stdin or b"").decode()
    for unknown in (replace(again, account="claude-clean-b"), replace(again, session_id="unknown")):
        assert "仅在任务与现有权限内执行" in (manager.prepare(unknown).stdin or b"").decode()
    assert "仅在任务与现有权限内执行" in (InvocationManager().prepare(again).stdin or b"").decode()

    # A blank session id names no session.
    manager._remember_bot_context(  # pyright: ignore[reportPrivateUsage]
        first,
        InvocationResult(InvocationStatus.SUCCEEDED, "claude", "", "   ", 1),
        bot_context_sent=True,
    )
    cached = manager._delivered_bot_context  # pyright: ignore[reportPrivateUsage]
    assert all(key[2].strip() for key in cached)

    # Remapping an account's directory mid-run must still record delivery against the original
    # launch-time directory so a subsequent turn in the new directory receives bot_context.
    remapped_home = tmp_path / "clean-claude-remapped"
    remapped_home.mkdir()
    slow_req = InvocationRequest(
        "claude", "SLOW_WRITE", work_dir, account="claude-clean", bot_context="ALPHA_PERSONA"
    )
    inv_id = manager.start(slow_req)
    prior_lines = len(trace_file.read_text(encoding="utf-8").splitlines())
    for _ in range(300):
        if len(trace_file.read_text(encoding="utf-8").splitlines()) > prior_lines:
            break
        await asyncio.sleep(0.01)
    accounts_doc["accounts"][0]["dir"] = str(remapped_home)
    accounts_path.write_text(json.dumps(accounts_doc), encoding="utf-8")
    remapped_done = await manager.wait(inv_id)
    assert remapped_done is not None and remapped_done.status is InvocationStatus.SUCCEEDED
    after_remap = manager.prepare(replace(slow_req, session_id=remapped_done.session_id))
    assert after_remap.extra_env["CLAUDE_CONFIG_DIR"] == str(remapped_home)
    assert "ALPHA_PERSONA" in (after_remap.stdin or b"").decode()

    # prepare() must resolve the named account directory once so cache lookup and child env
    # always agree even if accounts.json changes before adapter.prepare finishes.
    from agentnave import accounts as accounts_mod

    env_calls = 0
    real_env_for = accounts_mod.env_for

    def counting_env_for(adapter: Any, account: str | None) -> dict[str, str]:
        nonlocal env_calls
        env_calls += 1
        return real_env_for(adapter, account)

    with monkeypatch.context() as single_read:
        single_read.setattr(accounts_mod, "env_for", counting_env_for)
        prepared_once = manager.prepare(replace(slow_req, session_id=remapped_done.session_id))
    assert env_calls == 1
    assert prepared_once.bot_context_account == accounts_mod.normal_dir(
        prepared_once.extra_env["CLAUDE_CONFIG_DIR"]
    )


def _seed_legacy_room_and_delegation_data(
    data_dir: Path, work_dir: Path, bots_root: Path
) -> tuple[str, str, str, str]:
    """Seed a legacy bot-room (with bot_offer + room session) and a legacy delegation-tree
    conversation (including an interrupted running task) directly into SQLite."""
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager
    from agentnave.host import Host
    from agentnave.store import (
        BOT_ROOM_HOST,
        Conversation,
        EntryRecord,
        Record,
        RoundRecord,
        SeatRecord,
        SeatRunRecord,
        SessionRecord,
        TaskRecord,
        now,
    )

    convs = Conversations(InvocationManager(), data_dir, host=Host("claude", "env"))
    db = convs.db
    locks_dir = data_dir / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    ws_room = convs.new_manager_session("tray-legacy-room")
    ws_boss = convs.new_manager_session("boss-legacy")
    room_id = "legacy-room-conv"
    round_id = "legacy-room-round-1"
    room_state = Conversation(
        id=room_id,
        title="总管与团队旧房间",
        kind="show",
        created=now(),
        cwd=str(work_dir),
        manager_session=ws_room,
        host=BOT_ROOM_HOST,
        seats=[
            SeatRecord(
                id="alpha",
                provider="claude",
                cwd=str(bots_root / "alpha"),
                account="claude-clean",
                role="架构师",
                bot="alpha",
                bot_dir=str(bots_root / "alpha"),
                room_id="dm-alpha",
            ),
            SeatRecord(
                id="steward",
                provider="claude",
                cwd=str(bots_root / "steward"),
                account="claude-clean",
                role="总管",
                bot="steward",
                bot_dir=str(bots_root / "steward"),
                room_id="dm-alpha",
            ),
        ],
        sessions={"alpha": SessionRecord()},
        rounds=[
            RoundRecord(
                number=1,
                id=round_id,
                order="parallel",
                status="finished",
                seats=[
                    SeatRunRecord(
                        seat_id="alpha",
                        invocation_id="legacy-seat-inv-1",
                        status="succeeded",
                        session_id="sess-alpha",
                        output="旧房间历史回复",
                    )
                ],
            )
        ],
        entries=[
            EntryRecord(round=1, kind="task", text="帮我建一个评审 Bot", time=now()),
            EntryRecord(
                round=1,
                kind="bot_offer",
                seat="steward",
                text="提议新建 Bot：评审员 (reviewer) — 代码审查",
                time=now(),
                bot_offer={
                    "offer_id": "offer-123",
                    "id": "reviewer",
                    "name": "评审员",
                    "description": "代码审查",
                    "provider": "claude",
                    "account": "claude-clean",
                    "model": "claude-sonnet-4-6",
                },
            ),
        ],
    )
    Record.create(db, locks_dir, room_state).release()

    tree_id = "legacy-delegation-conv"
    tree_state = Conversation(
        id=tree_id,
        title="旧派活树历史",
        kind="task",
        created=now(),
        cwd=str(work_dir),
        manager_session=ws_boss,
        host="claude",
        tasks=[
            TaskRecord(
                id="t-root",
                provider="claude",
                model="claude-sonnet-4-6",
                cwd=str(work_dir),
                prompt="总任务",
                time=now(),
                status="succeeded",
                bot="alpha",
                bot_dir=str(bots_root / "alpha"),
                invocation_id="inv-root",
                root_invocation_id="inv-root",
                delegation_depth=1,
                output="根任务完成",
            ),
            TaskRecord(
                id="t-child",
                provider="claude",
                model="claude-sonnet-4-6",
                cwd=str(work_dir),
                prompt="子任务",
                time=now(),
                status="succeeded",
                bot="beta",
                bot_dir=str(bots_root / "beta"),
                invocation_id="inv-child",
                parent_invocation_id="inv-root",
                root_invocation_id="inv-root",
                dispatched_by="alpha",
                delegation_depth=2,
                output="子任务完成",
            ),
        ],
    )
    Record.create(db, locks_dir, tree_state).release()

    interrupted_id = "legacy-jump-interrupted"
    interrupted_state = Conversation(
        id=interrupted_id,
        title="跳版中断任务",
        kind="task",
        created=now(),
        cwd=str(work_dir),
        manager_session=ws_boss,
        host="claude",
        tasks=[
            TaskRecord(
                id="t-running",
                provider="claude",
                model="claude-sonnet-4-6",
                cwd=str(work_dir),
                prompt="升级前未结任务",
                time=now(),
                status="running",
                bot="alpha",
                bot_dir=str(bots_root / "alpha"),
            )
        ],
    )
    Record.create(db, locks_dir, interrupted_state).release()
    return room_id, round_id, tree_id, interrupted_id


@pytest.mark.asyncio
async def test_bot_memory_actions_and_legacy_room_read_only_retention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch, bots_version=3)
    room_id, _round_id, tree_id, interrupted_id = _seed_legacy_room_and_delegation_data(
        data_dir, work_dir, bots_root
    )
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")

    async with Client(mcp) as client:
        # 1) Memory overview, save_profile (optimistic lock), recall (including symlinked root),
        # and start_import all keep working.
        ov = _payload(
            (
                await client.call_tool("bot_memory_action", {"action": "overview", "bot": "alpha"})
            ).structured_content
        )
        assert ov["bot"] == "alpha" and ov["profile_sha"]

        conflict = await client.call_tool(
            "bot_memory_action",
            {
                "action": "save_profile",
                "bot": "alpha",
                "new_profile": "- 冲突写入\n",
                "expected_profile_sha": "0" * 64,
            },
        )
        assert conflict.is_error

        saved = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "save_profile",
                        "bot": "alpha",
                        "new_profile": "- 精简后档案：输出先给结论\n",
                        "expected_profile_sha": ov["profile_sha"],
                    },
                )
            ).structured_content
        )
        profile = bots_root / "alpha" / "PROFILE.md"
        assert profile.read_text(encoding="utf-8") == "- 精简后档案：输出先给结论\n"
        assert saved["profile_sha"] != ov["profile_sha"]
        history = (data_dir / "memory-history" / "bot-alpha.jsonl").read_text(encoding="utf-8")
        assert '"by": "app"' in history

        recalled = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {"action": "recall", "bot": "alpha", "query": "周报"},
                )
            ).structured_content
        )
        assert [(m["scope"], m.get("file")) for m in recalled["matches"]] == [
            ("general", "life.md")
        ]
        linked = tmp_path / "linked-memory"
        linked.symlink_to(tmp_path / ".agentnave-memory", target_is_directory=True)
        (data_dir / "settings.json").write_text(
            json.dumps({"version": 1, "memory": {"root": str(linked), "apps": {}}}),
            encoding="utf-8",
        )
        via_link = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {"action": "recall", "bot": "alpha", "query": "周报"},
                )
            ).structured_content
        )
        assert [m.get("file") for m in via_link["matches"]] == ["life.md"]
        for retired in ("resolve_pending", "promote_to_shared", "start_dream", "apply_dream"):
            gone = await client.call_tool("bot_memory_action", {"action": retired, "bot": "alpha"})
            assert gone.is_error

        imp = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "start_import",
                        "bot": "alpha",
                        "raw_text": "## Instructions\n[2026-11-01] - 回复先给结论",
                        "wait": True,
                        "manager_session_id": "tray-import",
                    },
                )
            ).structured_content
        )
        assert imp["bot"] == "alpha"
        assert not (tmp_path / ".agentnave-memory" / "inbox.md").exists()

        # 2) Legacy bot-room (with bot_offer), legacy delegation tree, and jump-version
        # interrupted tasks remain readable and never fabricate recovery.
        room_read = _payload(
            (
                await client.call_tool(
                    "read_conversation",
                    {"conversation_id": room_id, "manager_session_id": "tray-legacy-room"},
                )
            ).structured_content
        )
        messages = room_read["messages"]
        offer_entries = [m for m in messages if m.get("kind") == "bot_offer"]
        assert len(offer_entries) == 1
        assert "reviewer" in str(offer_entries[0]["text"])

        tree_read = _payload(
            (
                await client.call_tool(
                    "read_conversation",
                    {"conversation_id": tree_id, "manager_session_id": "boss-legacy"},
                )
            ).structured_content
        )
        assert len(tree_read["tasks"]) == 2
        assert {t["bot"] for t in tree_read["tasks"]} == {"alpha", "beta"}

        interrupted_read = _payload(
            (
                await client.call_tool(
                    "read_conversation",
                    {"conversation_id": interrupted_id, "manager_session_id": "boss-legacy"},
                )
            ).structured_content
        )
        assert interrupted_read["tasks"][0]["status"] == "interrupted"

    # Also verify SQLite persisted bot_offer payload and delegation lineage remain intact.
    from agentnave import views
    from agentnave.db import Database

    db = Database(data_dir)
    persisted_room, _ = db.load(room_id)
    room_proj = views.snapshot(persisted_room)
    director = cast(dict[str, Any], room_proj["director"])
    proj_messages = cast(list[dict[str, Any]], director["messages"])
    proj_offers = [e for e in proj_messages if e.get("kind") == "bot_offer"]
    assert len(proj_offers) == 1
    assert proj_offers[0]["bot_offer"]["offer_id"] == "offer-123"
    assert proj_offers[0]["bot_offer"]["id"] == "reviewer"
    persisted_tree, _ = db.load(tree_id)
    child_task = next(t for t in persisted_tree.tasks if t.id == "t-child")
    assert (
        child_task.parent_invocation_id,
        child_task.dispatched_by,
        child_task.delegation_depth,
    ) == (
        "inv-root",
        "alpha",
        2,
    )

    # 3) Retention cleanup must never delete legacy bot-room conversations even if old.
    import sqlite3
    import time

    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "history_retention_days": 30}), encoding="utf-8"
    )
    cleanup_expired(data_dir, now=time.time() + 120 * 86400)
    with sqlite3.connect(data_dir / "agentnave.db") as conn:
        ids = {row[0] for row in conn.execute("SELECT id FROM conversations").fetchall()}
    assert room_id in ids


@pytest.mark.asyncio
async def test_run_bot_room_removed_and_legacy_room_blocked_from_meetings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch, bots_version=3)
    room_id, round_id, _tree_id, _interrupted_id = _seed_legacy_room_and_delegation_data(
        data_dir, work_dir, bots_root
    )
    monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", raising=False)

    async with Client(mcp) as client:
        listed_names = [t.name for t in (await client.list_tools()).tools]
        assert "run_bot_room" not in listed_names
        assert "bot_memory_action" not in listed_names

        room_res = await client.call_tool(
            "run_bot_room",
            {"room_id": "dm-alpha", "prompt": "hi", "manager_session_id": "boss-1"},
        )
        assert room_res.is_error and "unknown tool" in str(room_res.content).lower()

        mem_res = await client.call_tool(
            "bot_memory_action", {"action": "overview", "bot": "alpha"}
        )
        assert mem_res.is_error and "private stdio client" in str(mem_res.content).lower()

        # Public meeting tools must still refuse controlling a legacy Bot room.
        hijack_decide = await client.call_tool(
            "decide_answers",
            {"round_id": round_id, "decisions": {"alpha": "publish"}},
        )
        assert hijack_decide.is_error and "bot room" in str(hijack_decide.content).lower()

        hijack_round = await client.call_tool(
            "run_round",
            {
                "group_id": room_id,
                "seats": ["alpha"],
                "prompt": "try driving legacy bot room via run_round",
                "manager_session_id": "tray-legacy-room",
            },
        )
        assert hijack_round.is_error and "bot room" in str(hijack_round.content).lower()

        hijack_post = await client.call_tool(
            "run_round",
            {
                "group_id": room_id,
                "prompt": "try posting into legacy bot room via run_round",
                "manager_session_id": "tray-legacy-room",
            },
        )
        assert hijack_post.is_error and "bot room" in str(hijack_post.content).lower()

    # Even for the tray private client, run_bot_room is gone, while bot_memory_action works
    # and strips AGENTNAVE_TRAY_PRIVATE_CLIENT from spawned child processes.
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    async with Client(mcp) as client:
        gone_private = await client.call_tool(
            "run_bot_room",
            {"room_id": "dm-alpha", "prompt": "hi", "manager_session_id": "tray-1"},
        )
        assert gone_private.is_error and "unknown tool" in str(gone_private.content).lower()

        imp = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "alpha",
                "raw_text": "- fact",
                "wait": True,
                "manager_session_id": "tray-env",
            },
        )
        assert not imp.is_error, imp.content
    traces = [
        json.loads(line)
        for line in trace_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(traces) == 1
    assert traces[0]["tray_private_env"] is None


@pytest.mark.asyncio
async def test_start_bot_rejects_legacy_room_session_and_snapshots_bot_dir_mid_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch, bots_version=3)
    _seed_legacy_room_and_delegation_data(data_dir, work_dir, bots_root)

    async with Client(mcp) as client:
        # Legacy room recorded sess-alpha in rounds[].seats[] (even with state.sessions cleared);
        # start_bot must still refuse resuming that room session.
        cross_resume = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "resume room session from start_bot",
                "session_id": "sess-alpha",
                "cwd": str(work_dir),
                "manager_session_id": "tray-legacy-room",
            },
        )
        assert cross_resume.is_error
        assert "meeting or bot room" in str(cross_resume.content).lower()

        # Moving the memory root while a turn is running leaves the Bot's home where it is.
        relocated = tmp_path / "relocated"
        relocated.mkdir()
        _git_init(work_dir)
        assert resolve_project(work_dir) is not None
        launch_facts = list_log_facts(bots_root / "alpha")
        started = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "SLOW_WRITE WRITE_MEMORIES",
                "cwd": str(work_dir),
                "wait": False,
                "manager_session_id": "boss-snapshot",
            },
        )
        assert not started.is_error
        inv_id = str(_payload(started.structured_content)["invocation_id"])

        _move_memory_root(data_dir, tmp_path / "relocated")

        waited = _payload(
            (
                await client.call_tool(
                    "wait", {"ids": [inv_id], "manager_session_id": "boss-snapshot"}
                )
            ).structured_content
        )
        assert _payload(waited["updates"][0])["status"] == "succeeded"
        after_move = _project_facts(bots_root, "alpha", work_dir)
        assert launch_facts == [] and any("uv 管理环境" in f["text"] for f in after_move)
        assert list(relocated.iterdir()) == []


@pytest.mark.asyncio
async def test_steward_retired_and_legacy_team_bot_runs_without_delegation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _clean_dir, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    steward_dir = bots_root / "steward"
    steward_dir.mkdir(parents=True)
    steward_entry = {
        "id": "steward",
        "name": "总管",
        "description": "引导建 Bot 并转交",
        "provider": "claude",
        "account": "claude-clean",
        "model": "claude-sonnet-4-6",
    }

    # Only steward configured -> start_bot must NOT be published and list_members.bots is empty.
    (data_dir / "bots.json").write_text(
        json.dumps({"version": 1, "steward_enabled": True, "bots": [steward_entry]}),
        encoding="utf-8",
    )
    async with Client(mcp) as client:
        tools = await client.list_tools()
        assert "start_bot" not in [tool.name for tool in tools.tools]
        listed = await client.call_tool("list_members", {})
        assert _payload(listed.structured_content).get("bots", []) == []

    # Steward + alpha (with legacy team field) -> steward is excluded and rejected on start_bot
    # and start_import; alpha still runs cleanly without <bot_team> or dispatch instructions.
    alpha_entry = {
        "id": "alpha",
        "name": "架构师",
        "description": "负责架构",
        "provider": "claude",
        "account": "claude-clean",
        "model": "claude-sonnet-4-6",
        "team": [{"kind": "bot", "id": "beta", "description": "文档"}],
    }
    beta_entry = {
        "id": "beta",
        "name": "文档员",
        "description": "负责文档",
        "provider": "claude",
        "account": "claude-clean",
        "model": "claude-sonnet-4-6",
    }
    (data_dir / "bots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "steward_enabled": True,
                "bots": [steward_entry, alpha_entry, beta_entry],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    async with Client(mcp) as client:
        tools = await client.list_tools()
        start_bot_tool = next(tool for tool in tools.tools if tool.name == "start_bot")
        bot_prop = _payload(start_bot_tool.input_schema["properties"])["bot"]
        assert "enum" not in bot_prop
        assert "alpha" in str(bot_prop["description"])
        assert "beta" in str(bot_prop["description"])
        assert "steward" not in str(bot_prop["description"])
        listed = await client.call_tool("list_members", {})
        assert [b["id"] for b in _payload(listed.structured_content)["bots"]] == ["alpha", "beta"]

        err = await client.call_tool(
            "start_bot",
            {
                "bot": "steward",
                "prompt": "hi",
                "cwd": str(work_dir),
                "manager_session_id": "boss-1",
            },
        )
        assert err.is_error and "retired" in str(err.content).lower()

        import_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "steward",
                "raw_text": "- fact",
                "manager_session_id": "tray-1",
            },
        )
        assert import_res.is_error and "retired" in str(import_res.content).lower()

        # Legacy overview read on steward remains available, while saving PROFILE.md is refused.
        ov = await client.call_tool("bot_memory_action", {"action": "overview", "bot": "steward"})
        assert not ov.is_error, ov.content
        ov_data = ov.structured_content
        assert ov_data is not None
        save_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "save_profile",
                "bot": "steward",
                "new_profile": "should not write",
                "expected_profile_sha": str(ov_data["profile_sha"]),
            },
        )
        assert save_res.is_error and "retired" in str(save_res.content).lower()
        assert not (steward_dir / "PROFILE.md").exists()

        # Alpha with legacy `team` still runs under its clean account binding, without delegation.
        ok = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "写架构方案",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-1",
            },
        )
        assert not ok.is_error, ok.content
    traces = [
        json.loads(line)
        for line in trace_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(traces) == 1
    head = traces[0]["head"]
    assert "ALPHA_PERSONA" in head
    assert "<bot_team>" not in head
    assert "dispatch --target" not in head
    assert "propose-bot" not in head
    assert "<steward_builtin_instructions>" not in head


@pytest.mark.asyncio
async def test_worker_cli_and_sidecar_reject_retired_dispatch_and_propose_bot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from agentnave.collab import worker_cli
    from agentnave.collab.sidecar import ENV_AUTH, ENV_DROPBOX, SidecarError
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager

    data_dir, bots_root, _clean_dir, _work_dir = _setup_bots_fixture(tmp_path, monkeypatch)

    # 1) worker_cli physically no longer exposes dispatch or propose-bot subcommands.
    for argv in (
        ["dispatch", "--target", "beta", "--prompt", "hi"],
        ["propose-bot", "--id", "reviewer", "--name", "评审", "--description", "审查"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            worker_cli.main(argv)
        assert exc_info.value.code == 2

    # 2) Sidecar rejects raw HTTP and File-Drop dispatch / propose-bot actions with 400
    # unsupported_action, while keeping note and recall-memory working.
    convs = Conversations(InvocationManager(), data_dir)
    try:
        env = await convs.collab.register_worker_channel(
            invocation_id="inv-bot-1",
            workspace_id="ws-1",
            conversation_id="conv-1",
            bot_memory=(bots_root / "alpha", tmp_path / ".agentnave-memory"),
        )
        token = env[ENV_AUTH]
        retired_payloads: list[dict[str, object]] = [
            {"action": "dispatch", "target": "beta", "prompt": "hi"},
            {
                "action": "propose-bot",
                "id": "reviewer",
                "name": "评审",
                "description": "审查",
            },
        ]
        for retired_payload in retired_payloads:
            with pytest.raises(SidecarError) as exc_info:
                await convs.collab.sidecar.dispatch_action("inv-bot-1", token, retired_payload)
            assert exc_info.value.status == 400
            assert exc_info.value.code == "unsupported_action"

        # File-Drop transport also rejects retired actions.
        dropbox = Path(env[ENV_DROPBOX])
        resp = await asyncio.to_thread(
            worker_cli._send_dropbox,  # pyright: ignore[reportPrivateUsage]
            dropbox,
            token,
            {"action": "dispatch", "target": "beta", "prompt": "hi"},
            5.0,
        )
        assert resp["ok"] is False and resp["code"] == "unsupported_action"

        # Existing primitives (note, recall-memory) still work.
        note_res = await convs.collab.sidecar.dispatch_action(
            "inv-bot-1", token, {"action": "note", "body": "progress"}
        )
        assert note_res["ok"] is True
        recall_res = await convs.collab.sidecar.dispatch_action(
            "inv-bot-1", token, {"action": "recall-memory", "query": "周报"}
        )
        assert recall_res["ok"] is True and recall_res["items"]
    finally:
        await convs.collab.close()
