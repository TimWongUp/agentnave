"""End-to-end MCP tests for start_bot, Bot rooms, and Bot memory operations (ADR-0144)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from mcp.client import Client

from agentnave import mcp_runtime
from agentnave.adapters.base import AdapterHooks
from agentnave.bot_memory import list_log_facts, list_pending
from agentnave.core import SUBAGENT_INSTRUCTIONS, TASK_SEPARATOR
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.retention import cleanup as cleanup_expired
from agentnave.t3 import reset_t3_mode_cache


def _meetings_mode(_host: Host) -> Literal["meetings"]:
    return "meetings"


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
        f"assert prompt.startswith({SUBAGENT_INSTRUCTIONS!r})\n"
        f"head, task = prompt.split({TASK_SEPARATOR!r}, 1)\n"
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
            f'@"{sys.executable}" "%~dp0claude.py" %*\n', encoding="utf-8"
        )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    def _installed(_self: object) -> bool:
        return True

    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)
    return trace_file


def _setup_bots_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    clean_account: bool = True,
    with_rooms: bool = True,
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
    alpha_dir = bots_root / "bots" / "alpha"
    beta_dir = bots_root / "bots" / "beta"
    shared_dir = bots_root / "_shared"
    alpha_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    shared_dir.mkdir(parents=True)
    (alpha_dir / "CLAUDE.md").write_text("ALPHA_PERSONA: 专注架构设计。", encoding="utf-8")
    (beta_dir / "CLAUDE.md").write_text("BETA_PERSONA: 专注运营文案。", encoding="utf-8")
    (shared_dir / "PROFILE.md").write_text("- 称呼用户 Tim\n", encoding="utf-8")
    (alpha_dir / "PROFILE.md").write_text("- 输出先给结论\n", encoding="utf-8")

    bots_doc = {
        "version": 1,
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
                    "access": "read",
                },
                {
                    "id": "team-room",
                    "kind": "group",
                    "title": "产品研发群",
                    "bots": ["alpha", "beta"],
                    "lead_bot": "alpha",
                    "cwd": str(work_dir),
                    "access": "read",
                },
                {
                    "id": "no-lead-room",
                    "kind": "group",
                    "title": "无主管群",
                    "bots": ["alpha", "beta"],
                    "cwd": str(work_dir),
                    "access": "read",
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
            "access",
            "wait",
            "manager_session_id",
            "manager_model",
        }
        bot_schema = _payload(props["bot"])
        assert bot_schema["enum"] == ["alpha", "beta"]
        assert "架构师" in str(bot_schema["description"])

        members_res = await client.call_tool("list_members", {})
        members_data = _payload(members_res.structured_content)
        assert [item["id"] for item in members_data["bots"]] == ["alpha", "beta"]

    # T3 main vs child thread: identical list_tools projection, start_bot published, child refused.
    _install_bot_fake_claude(tmp_path, monkeypatch)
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
        continuation_id = _payload(done.structured_content)["updates"][0]["queued_continuation"][
            "next_invocation_id"
        ]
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

    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:abc")
    reset_t3_mode_cache()
    async with Client(mcp) as client:
        child_tools = await client.list_tools()
        assert [t.model_dump() for t in child_tools.tools] == [
            t.model_dump() for t in main_tools.tools
        ]
        for refused_tool, args in (
            (
                "start_bot",
                {"bot": "alpha", "prompt": "hi", "cwd": str(work_dir), "manager_session_id": "s"},
            ),
            (
                "send_to_agent",
                {
                    "invocation_id": invocation_id,
                    "mode": "cancel_queue",
                    "manager_session_id": "t3-main-1",
                },
            ),
            (
                "run_bot_room",
                {"room_id": "dm-alpha", "prompt": "hi", "manager_session_id": "s"},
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


@pytest.mark.asyncio
async def test_start_bot_requires_clean_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_bot_fake_claude(tmp_path, monkeypatch)
    _, _, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch, clean_account=False)
    async with Client(mcp) as client:
        res = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "check",
                "cwd": str(work_dir),
                "manager_session_id": "boss-1",
            },
        )
        assert res.is_error
        assert "clean" in str(res.content).lower()


@pytest.mark.asyncio
async def test_start_bot_e2e_context_memory_resume_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    _, bots_root, clean_dir, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    # Initialize git repo in work_dir so write-task auto-isolation can run.
    subprocess.run(["git", "init", "-b", "main"], cwd=work_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=work_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=work_dir, check=True)
    (work_dir / "a.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=work_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=work_dir, check=True, capture_output=True)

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
        assert any("review" in str(w).lower() for w in warnings)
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
        assert "称呼用户 Tim" in traces[0]["head"]
        assert "输出先给结论" in traces[0]["head"]
        assert "recall-memory" in traces[0]["head"]

        # Verify private log written, global profile queued in _shared/pending.json, secret blocked.
        alpha_facts = list_log_facts(bots_root / "bots" / "alpha")
        assert any("uv 管理环境" in f["text"] for f in alpha_facts)
        assert not any("sk-supersecret" in f["text"] for f in alpha_facts)
        shared_pending = list_pending(bots_root / "_shared")
        assert len(shared_pending) == 1
        assert shared_pending[0]["tier"] == "profile"
        assert "中文短句汇报" in shared_pending[0]["text"]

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
            "失败不应写入" in f["text"] for f in list_log_facts(bots_root / "bots" / "alpha")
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
async def test_bot_rooms_on_demand_pass_retention_and_memory_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _, _ = _setup_bots_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")

    async with Client(mcp) as client:
        # 1) Direct room (single bot) works and is marked host='bot-room' (exempt from retention).
        dm = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "你好架构师",
                "wait": True,
                "manager_session_id": "tray-dm-alpha",
            },
        )
        assert not dm.is_error
        dm_payload = _payload(dm.structured_content)
        dm_group_id = str(dm_payload["group_id"])
        assert dm_payload["members"][0]["bot"] == "alpha"

        # 2) Group room without lead_bot refuses unmentioned broadcasts.
        refused_no_lead = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "no-lead-room",
                "prompt": "谁在",
                "manager_session_id": "tray-no-lead",
            },
        )
        assert refused_no_lead.is_error
        assert "lead_bot" in str(refused_no_lead.content)

        # 3) Group room with lead_bot wakes only lead_bot when unmentioned; beta has zero calls.
        r1 = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "team-room",
                "prompt": "第一条讨论主题",
                "wait": True,
                "manager_session_id": "tray-team",
            },
        )
        assert not r1.is_error
        r1_data = _payload(r1.structured_content)
        group_id = str(r1_data["group_id"])
        assert [s["seat_id"] for s in r1_data["round"]["seats"]] == ["alpha"]

        # Next turn explicitly mentions beta: beta wakes and catches up on missed message via cursor.
        r2 = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "team-room",
                "conversation_id": group_id,
                "prompt": "请运营补充",
                "mentions": ["beta"],
                "wait": True,
                "manager_session_id": "tray-team",
            },
        )
        assert not r2.is_error
        r2_data = _payload(r2.structured_content)
        assert [s["seat_id"] for s in r2_data["round"]["seats"]] == ["beta"]

        # Next turn uses all_members=True: beta replies [PASS] (skipped=True), alpha writes memory.
        r3 = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "team-room",
                "conversation_id": group_id,
                "prompt": "SAY_PASS_IF_BETA WRITE_MEMORIES",
                "all_members": True,
                "is_winding_down": True,
                "wait": True,
                "manager_session_id": "tray-team",
            },
        )
        assert not r3.is_error
        r3_wait = _payload(_payload(r3.structured_content)["wait"])
        r3_round = _payload(r3_wait["rounds"][0])
        seats_by_id = {s["seat_id"]: s for s in r3_round["seats"]}
        assert seats_by_id["beta"]["skipped"] is True
        assert "output" not in seats_by_id["beta"]
        assert seats_by_id["alpha"]["status"] == "succeeded"

        # Verify beta actually caught up on '第一条讨论主题' in r2.
        traces = [
            json.loads(line)
            for line in trace_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        beta_r2 = [t for t in traces if "BETA_PERSONA" in t["head"] and "请运营补充" in t["task"]]
        assert len(beta_r2) == 1
        assert "第一条讨论主题" in beta_r2[0]["task"]

        # 4) bot_memory_action: overview, resolve_pending, promote_to_shared, recall, import, dream.
        ov = _payload(
            (
                await client.call_tool(
                    "bot_memory_action", {"action": "overview", "scope": "shared", "bot": "alpha"}
                )
            ).structured_content
        )
        assert len(ov["pending"]) == 1
        pending_id = ov["pending"][0]["id"]
        approved = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "resolve_pending",
                        "scope": "shared",
                        "bot": "alpha",
                        "item_id": pending_id,
                        "decision": "approve",
                    },
                )
            ).structured_content
        )
        assert approved["item"]["status"] == "approved"
        assert "中文短句汇报" in (bots_root / "_shared" / "PROFILE.md").read_text(encoding="utf-8")

        alpha_facts = list_log_facts(bots_root / "bots" / "alpha")
        promoted = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "promote_to_shared",
                        "bot": "alpha",
                        "fact_ids": [alpha_facts[0]["fact_id"]],
                    },
                )
            ).structured_content
        )
        assert promoted["result"]["created"] == [alpha_facts[0]["fact_id"]]

        recalled = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {"action": "recall", "bot": "alpha", "query": "uv"},
                )
            ).structured_content
        )
        assert len(recalled["matches"]) >= 1

        dream_started = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "start_dream",
                        "bot": "alpha",
                        "wait": True,
                        "manager_session_id": "tray-dream",
                    },
                )
            ).structured_content
        )
        assert Path(dream_started["backup"]).is_dir()

        dream_applied = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "apply_dream",
                        "bot": "alpha",
                        "new_profile": "- 精简后档案：输出先给结论",
                        "summary_text": "完成首轮日志整理",
                    },
                )
            ).structured_content
        )
        assert dream_applied["profile_updated"] is True
        assert dream_applied["summary_written"] is True

        imp = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "start_import",
                        "bot": "alpha",
                        "scope": "shared",
                        "raw_text": "## Instructions\n[2026-11-01] - 回复先给结论",
                        "wait": True,
                        "manager_session_id": "tray-import",
                    },
                )
            ).structured_content
        )
        assert imp["bot"] == "alpha"
        assert any("回复先给结论" in p["text"] for p in list_pending(bots_root / "_shared"))

    # 5) Retention cleanup must never delete bot-room conversations even if old.
    import sqlite3
    import time

    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "history_retention_days": 30}), encoding="utf-8"
    )
    cleanup_expired(data_dir, now=time.time() + 120 * 86400)
    with sqlite3.connect(data_dir / "agentnave.db") as conn:
        ids = {row[0] for row in conn.execute("SELECT id FROM conversations").fetchall()}
    assert dm_group_id in ids
    assert group_id in ids


@pytest.mark.asyncio
async def test_tray_private_tools_rejected_without_env_and_stripped_from_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    _setup_bots_fixture(tmp_path, monkeypatch)
    monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", raising=False)

    async with Client(mcp) as client:
        for tool_name, args in (
            (
                "run_bot_room",
                {"room_id": "dm-alpha", "prompt": "hi", "manager_session_id": "boss-1"},
            ),
            ("bot_memory_action", {"action": "overview", "bot": "alpha"}),
        ):
            res = await client.call_tool(tool_name, args)
            assert res.is_error
            assert "private stdio client" in str(res.content).lower()

    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    async with Client(mcp) as client:
        dm = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "check env stripped",
                "wait": True,
                "manager_session_id": "tray-dm-env",
            },
        )
        assert not dm.is_error
        dm_payload = _payload(dm.structured_content)
        dm_group_id = str(dm_payload["group_id"])
        dm_round_id = str(_payload(dm_payload["round"])["round_id"])
    traces = [
        json.loads(line)
        for line in trace_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(traces) == 1
    assert traces[0]["tray_private_env"] is None

    # Public meeting tools (run_round / decide_answers, even on a fresh server restart before any
    # in-memory load) must never control a Bot room.
    monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", raising=False)
    async with Client(mcp) as client:
        hijack_decide = await client.call_tool(
            "decide_answers",
            {"round_id": dm_round_id, "decisions": {"alpha": "publish"}},
        )
        assert hijack_decide.is_error
        assert "bot room" in str(hijack_decide.content).lower()

        hijack_round = await client.call_tool(
            "run_round",
            {
                "group_id": dm_group_id,
                "seats": ["alpha"],
                "prompt": "try driving bot room via run_round",
                "manager_session_id": "tray-dm-env",
            },
        )
        assert hijack_round.is_error
        assert "bot room" in str(hijack_round.content).lower()

        hijack_post = await client.call_tool(
            "run_round",
            {
                "group_id": dm_group_id,
                "prompt": "try posting into bot room via run_round",
                "manager_session_id": "tray-dm-env",
            },
        )
        assert hijack_post.is_error
        assert "bot room" in str(hijack_post.content).lower()


@pytest.mark.asyncio
async def test_queued_continuation_preserves_bot_identity_and_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_bot_fake_claude(tmp_path, monkeypatch)
    _, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_runtime, "orchestration_mode", _meetings_mode)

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

        # Queued continuation must still settle memories into alpha's logs and _shared pending.
        assert any("uv 管理环境" in f["text"] for f in list_log_facts(bots_root / "bots" / "alpha"))
        assert any("中文短句汇报" in p["text"] for p in list_pending(bots_root / "_shared"))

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
async def test_start_bot_rejects_room_session_and_snapshots_bot_dir_mid_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")

    async with Client(mcp) as client:
        # 1) Bot room produces sess-alpha; start_bot must refuse resuming that room session.
        dm = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "room hello",
                "wait": True,
                "manager_session_id": "shared-boss",
            },
        )
        assert not dm.is_error
        dm_group_id = str(_payload(dm.structured_content)["group_id"])
        cross_resume = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "resume room session from start_bot",
                "session_id": "sess-alpha",
                "cwd": str(work_dir),
                "manager_session_id": "shared-boss",
            },
        )
        assert cross_resume.is_error
        assert "meeting or bot room" in str(cross_resume.content).lower()

        # Even if a later room round fails and clears current state.sessions, start_bot must still
        # refuse resuming the earlier room session_id recorded in round history.
        failed_round = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "conversation_id": dm_group_id,
                "prompt": "FAIL_NOW",
                "wait": True,
                "manager_session_id": "shared-boss",
            },
        )
        assert not failed_round.is_error
        failed_payload = _payload(failed_round.structured_content)
        failed_round_id = str(_payload(failed_payload["round"])["round_id"])
        if _payload(failed_payload["wait"]).get("pending_ids"):
            await client.call_tool(
                "wait", {"ids": [failed_round_id], "manager_session_id": "shared-boss"}
            )
        after_fail_resume = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "resume room session after failure cleared active session",
                "session_id": "sess-alpha",
                "cwd": str(work_dir),
                "manager_session_id": "shared-boss",
            },
        )
        assert after_fail_resume.is_error
        assert "meeting or bot room" in str(after_fail_resume.content).lower()

        # 2) Moving the memory root while a turn is running must still settle into the original
        # launch-time directory, never the newly configured directory.
        relocated_dir = tmp_path / "relocated" / "bots" / "alpha"
        relocated_dir.mkdir(parents=True)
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
        assert any("uv 管理环境" in f["text"] for f in list_log_facts(bots_root / "bots" / "alpha"))
        assert list_log_facts(relocated_dir) == []

        # 3) A rejected run_bot_room while a round is busy must not overwrite the running seat's
        # bot_dir snapshot or leak its worker channel.
        relocated_dir_2 = tmp_path / "relocated-2" / "bots" / "alpha"
        relocated_dir_2.mkdir(parents=True)
        (relocated_dir / "CLAUDE.md").write_text("ALPHA_PERSONA: relocated", encoding="utf-8")
        (relocated_dir_2 / "CLAUDE.md").write_text("ALPHA_PERSONA: relocated2", encoding="utf-8")
        busy_start = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "SLOW_WRITE WRITE_MEMORIES",
                "wait": False,
                "manager_session_id": "tray-busy-room",
            },
        )
        assert not busy_start.is_error
        busy_payload = _payload(busy_start.structured_content)
        busy_group_id = str(busy_payload["group_id"])
        busy_round_id = str(_payload(busy_payload["round"])["round_id"])

        _move_memory_root(data_dir, tmp_path / "relocated-2")

        rejected_busy = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "conversation_id": busy_group_id,
                "prompt": "concurrent rejected turn",
                "wait": False,
                "manager_session_id": "tray-busy-room",
            },
        )
        assert rejected_busy.is_error
        assert "running round" in str(rejected_busy.content).lower()

        busy_done = await client.call_tool(
            "wait", {"ids": [busy_round_id], "manager_session_id": "tray-busy-room"}
        )
        assert not busy_done.is_error
        assert any("uv 管理环境" in f["text"] for f in list_log_facts(relocated_dir))
        assert list_log_facts(relocated_dir_2) == []
        inv_list = _payload((await client.call_tool("list_invocations", {})).structured_content)
        assert inv_list["restart_safe"] is True


@pytest.mark.asyncio
async def test_room_ownership_recall_channel_import_mode_and_dream_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    _, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")

    async with Client(mcp) as client:
        # Seed a fact in alpha's log so recall-memory inside a room has data to retrieve.
        seed = await client.call_tool(
            "start_bot",
            {
                "bot": "alpha",
                "prompt": "WRITE_MEMORIES",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-seed",
            },
        )
        assert not seed.is_error

        # 1) Bot room seat receives recall-memory channel and can invoke worker_cli recall-memory.
        dm = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "RECALL_IN_ROOM",
                "wait": True,
                "manager_session_id": "tray-c3",
            },
        )
        assert not dm.is_error
        dm_payload = _payload(dm.structured_content)
        dm_group_id = str(dm_payload["group_id"])
        dm_round = _payload(_payload(dm_payload["wait"])["rounds"][0])
        dm_out = str(_payload(dm_round["seats"][0])["output"])
        assert "RECALL:0:" in dm_out
        assert "uv 管理环境" in dm_out

        traces = [
            json.loads(line)
            for line in trace_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        room_trace = [t for t in traces if "RECALL_IN_ROOM" in t["task"]]
        assert len(room_trace) == 1
        assert room_trace[0]["has_worker_url"] is True
        assert "recall-memory" in room_trace[0]["head"]

        # 2) run_bot_room rejects conversation_id belonging to another room.
        wrong_room = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "team-room",
                "conversation_id": dm_group_id,
                "prompt": "wrong room",
                "manager_session_id": "tray-c3",
            },
        )
        assert wrong_room.is_error
        assert "does not belong to bot room" in str(wrong_room.content).lower()

        # 3) start_import(scope="shared") routes even untagged proposals to _shared/pending.json,
        # never directly into private logs.
        before_private = len(list_log_facts(bots_root / "bots" / "alpha"))
        imp = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "alpha",
                "scope": "shared",
                "raw_text": "IMPORT_UNTAGGED\n偏好简洁输出",
                "wait": True,
                "manager_session_id": "tray-import-mode",
            },
        )
        assert not imp.is_error
        assert len(list_log_facts(bots_root / "bots" / "alpha")) == before_private
        assert any(
            "未带全局标签的导入条目" in p["text"] for p in list_pending(bots_root / "_shared")
        )

        # 4) start_dream(scope="shared") backs up _shared, suppresses auto memory writes, and
        # enforces expected_profile_sha CAS + dream_id idempotency.
        dream = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_dream",
                "bot": "alpha",
                "scope": "shared",
                "wait": True,
                "manager_session_id": "tray-dream-shared",
            },
        )
        assert not dream.is_error
        dream_data = _payload(dream.structured_content)
        assert dream_data["scope"] == "shared"
        assert str(bots_root / "_shared" / ".backups") in str(dream_data["backup"])
        assert len(list_log_facts(bots_root / "bots" / "alpha")) == before_private
        assert not any(
            "Dream 不应自动写日志" in f["text"]
            for f in list_log_facts(bots_root / "bots" / "alpha")
        )

        base_sha = str(dream_data["base_profile_sha"])
        dream_id = str(dream_data["dream_id"])

        # Concurrent edit to _shared/PROFILE.md causes apply_dream with stale SHA to fail.
        shared_profile = bots_root / "_shared" / "PROFILE.md"
        shared_profile.write_text("- 称呼用户 Tim\n- 刚批准的新条款\n", encoding="utf-8")
        stale = await client.call_tool(
            "bot_memory_action",
            {
                "action": "apply_dream",
                "bot": "alpha",
                "scope": "shared",
                "new_profile": "- 旧 Dream 覆盖\n",
                "summary_text": "stale",
                "expected_profile_sha": base_sha,
                "dream_id": dream_id,
            },
        )
        assert stale.is_error
        assert "profile.md changed" in str(stale.content).lower()

        # Re-read fresh profile_sha from overview, apply once, then replay idempotently.
        ov = _payload(
            (
                await client.call_tool(
                    "bot_memory_action", {"action": "overview", "scope": "shared", "bot": "alpha"}
                )
            ).structured_content
        )
        fresh_sha = str(ov["profile_sha"])
        ok1 = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "apply_dream",
                        "bot": "alpha",
                        "scope": "shared",
                        "new_profile": "- 整理后的全局档案\n",
                        "summary_text": "整理全局记忆",
                        "expected_profile_sha": fresh_sha,
                        "dream_id": dream_id,
                    },
                )
            ).structured_content
        )
        assert ok1["already_applied"] is False
        assert ok1["profile_updated"] is True

        ok2 = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "apply_dream",
                        "bot": "alpha",
                        "scope": "shared",
                        "new_profile": "- 重复提交不应生效\n",
                        "summary_text": "重复提交",
                        "expected_profile_sha": fresh_sha,
                        "dream_id": dream_id,
                    },
                )
            ).structured_content
        )
        assert ok2["already_applied"] is True
        assert shared_profile.read_text(encoding="utf-8") == "- 整理后的全局档案\n"


@pytest.mark.asyncio
async def test_room_config_change_rejected_on_stale_conversation_and_custom_dir_shares_global(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")

    # Add another bot; its global memory shares bots_root/_shared with the rest.
    custom_dir = bots_root / "bots" / "gamma"
    custom_dir.mkdir(parents=True)
    (custom_dir / "CLAUDE.md").write_text("GAMMA_PERSONA", encoding="utf-8")
    (custom_dir / "logs").mkdir()
    (custom_dir / "logs" / "2026-12.md").write_text(
        "- [2026-12-01] [f-11223344] 自定义目录事实\n", encoding="utf-8"
    )
    bots_doc = json.loads((data_dir / "bots.json").read_text(encoding="utf-8"))
    bots_doc["bots"].append(
        {
            "id": "gamma",
            "name": "自定义",
            "description": "自定义目录 Bot",
            "provider": "claude",
            "account": "claude-clean",
            "model": "claude-opus-5-5",
        }
    )
    (data_dir / "bots.json").write_text(json.dumps(bots_doc), encoding="utf-8")

    # Switch dm-alpha to write first, open conversation, then switch to read and verify stale conv rejected.
    rooms_doc = json.loads((data_dir / "bot-rooms.json").read_text(encoding="utf-8"))
    for room in rooms_doc["rooms"]:
        if room["id"] == "dm-alpha":
            room["access"] = "write"
            room["cwd"] = str(work_dir)
    (data_dir / "bot-rooms.json").write_text(json.dumps(rooms_doc), encoding="utf-8")

    async with Client(mcp) as client:
        first = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "hello write",
                "wait": True,
                "manager_session_id": "tray-config-check",
            },
        )
        assert not first.is_error
        group_id = str(_payload(first.structured_content)["group_id"])

        for room in rooms_doc["rooms"]:
            if room["id"] == "dm-alpha":
                room["access"] = "read"
        (data_dir / "bot-rooms.json").write_text(json.dumps(rooms_doc), encoding="utf-8")

        stale = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "conversation_id": group_id,
                "prompt": "should reject stale write session",
                "wait": False,
                "manager_session_id": "tray-config-check",
            },
        )
        assert stale.is_error
        assert "configuration changed" in str(stale.content).lower()

        # Starting fresh without stale conversation_id succeeds with the updated read-only config.
        fresh = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "fresh read-only turn",
                "wait": True,
                "manager_session_id": "tray-config-check",
            },
        )
        assert not fresh.is_error
        assert str(_payload(fresh.structured_content)["group_id"]) != group_id

        # Custom-dir gamma promotes to the exact same canonical _shared seen by overview(bot=None),
        # and start_import(scope="shared") settles its global proposals there too.
        promoted = await client.call_tool(
            "bot_memory_action",
            {"action": "promote_to_shared", "bot": "gamma", "fact_ids": ["f-11223344"]},
        )
        assert not promoted.is_error
        imported_shared = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "gamma",
                "scope": "shared",
                "raw_text": "IMPORT_UNTAGGED 自定义目录全局导入",
                "wait": True,
                "manager_session_id": "tray-config-check",
            },
        )
        assert not imported_shared.is_error
        shared_ov = _payload(
            (
                await client.call_tool(
                    "bot_memory_action", {"action": "overview", "scope": "shared"}
                )
            ).structured_content
        )
        assert shared_ov["dir"] == str(bots_root / "_shared")
        assert any("自定义目录事实" in f["text"] for f in shared_ov["facts"])
        assert any("未带全局标签的导入条目" in p["text"] for p in shared_ov["pending"])
        assert not (custom_dir.parent / "_shared").exists()

        # apply_dream rejects mismatched expected_dir inside Python lock.
        bad_dir_dream = await client.call_tool(
            "bot_memory_action",
            {
                "action": "apply_dream",
                "bot": "gamma",
                "scope": "private",
                "new_profile": "- 错目录\n",
                "summary_text": "bad dir",
                "expected_dir": str(bots_root / "bots" / "alpha"),
            },
        )
        assert bad_dir_dream.is_error
        assert "changed" in str(bad_dir_dream.content).lower()

        # POSIX literal backslash in cwd must not alias a nested directory.
        if sys.platform != "win32":
            bs_dir = tmp_path / r"a\b"
            nested_dir = tmp_path / "a" / "b"
            bs_dir.mkdir(parents=True)
            nested_dir.mkdir(parents=True)
            for room in rooms_doc["rooms"]:
                if room["id"] == "dm-alpha":
                    room["cwd"] = str(bs_dir)
            (data_dir / "bot-rooms.json").write_text(json.dumps(rooms_doc), encoding="utf-8")
            bs_run = await client.call_tool(
                "run_bot_room",
                {
                    "room_id": "dm-alpha",
                    "prompt": "bs cwd",
                    "wait": True,
                    "manager_session_id": "tray-config-check",
                },
            )
            assert not bs_run.is_error
            bs_gid = str(_payload(bs_run.structured_content)["group_id"])
            for room in rooms_doc["rooms"]:
                if room["id"] == "dm-alpha":
                    room["cwd"] = str(nested_dir)
            (data_dir / "bot-rooms.json").write_text(json.dumps(rooms_doc), encoding="utf-8")
            bs_stale = await client.call_tool(
                "run_bot_room",
                {
                    "room_id": "dm-alpha",
                    "conversation_id": bs_gid,
                    "prompt": "should reject distinct cwd",
                    "wait": False,
                    "manager_session_id": "tray-config-check",
                },
            )
            assert bs_stale.is_error
            assert "configuration changed" in str(bs_stale.content).lower()

        # Replacing _shared with a symlink to outside must be rejected on both read and write.
        outside = tmp_path / "outside-shared"
        outside.mkdir()
        shutil.rmtree(bots_root / "_shared")
        try:
            (bots_root / "_shared").symlink_to(outside, target_is_directory=True)
        except OSError:
            return
        bad_read = await client.call_tool(
            "bot_memory_action", {"action": "overview", "scope": "shared"}
        )
        assert bad_read.is_error
        bad_write = await client.call_tool(
            "bot_memory_action",
            {
                "action": "apply_dream",
                "scope": "shared",
                "new_profile": "- 越界写入\n",
                "summary_text": "bad",
            },
        )
        assert bad_write.is_error
        assert not (outside / "PROFILE.md").exists()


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
        (bots_root / "bots" / "alpha" / "PROFILE.md").write_text(
            "- 改成先列风险\n", encoding="utf-8"
        )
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
        assert "worker_cli" not in unchanged and "Bot 材料已更新" not in unchanged
    assert third.index("Bot 材料已更新") < third.index("<bot_materials>")
    assert "改成先列风险" in third and "输出先给结论" not in third
    assert "<bot_materials>" in fifth and "Bot 材料已更新" not in fifth


@pytest.mark.asyncio
async def test_room_seat_gets_channel_usage_once_and_skips_unchanged_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    _setup_bots_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    async with Client(mcp) as client:
        first = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "第一轮",
                "wait": True,
                "manager_session_id": "tray-room-dedup",
            },
        )
        assert not first.is_error, first.content
        group_id = str(_payload(first.structured_content)["group_id"])
        second = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "conversation_id": group_id,
                "prompt": "第二轮",
                "wait": True,
                "manager_session_id": "tray-room-dedup",
            },
        )
        assert not second.is_error, second.content
    traces = [
        json.loads(line)
        for line in trace_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(traces) == 2
    head = traces[0]["head"]
    assert "<bot_materials>" in head and head.count("worker_cli") == 1
    assert all(part in head for part in ("- `ask ", "milestone", "note", "fetch-ref"))
    assert "<bot_materials>" not in traces[1]["head"] and "worker_cli" not in traces[1]["head"]
    assert "第二轮" in traces[1]["task"]


@pytest.mark.asyncio
async def test_group_bot_room_without_cwd_keeps_each_bot_in_its_own_home_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_root, bots_root, _, _ = _setup_bots_fixture(tmp_path, monkeypatch)
    # Remove explicit cwd from the multi-bot room so each seat falls back to its own bot dir.
    rooms_path = data_root / "bot-rooms.json"
    rooms_doc = json.loads(rooms_path.read_text(encoding="utf-8"))
    for room in rooms_doc["rooms"]:
        if room["kind"] == "group":
            room.pop("cwd", None)
    rooms_path.write_text(json.dumps(rooms_doc), encoding="utf-8")
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    async with Client(mcp) as client:
        res = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "team-room",
                "all_members": True,
                "prompt": "各自报一下自己的目录",
                "wait": True,
                "manager_session_id": "tray-room-cwd",
            },
        )
        assert not res.is_error, res.content
        payload = _payload(res.structured_content)
        members = {m["id"]: m["cwd"] for m in payload["members"]}
        assert Path(members["alpha"]).resolve() == (bots_root / "bots" / "alpha").resolve()
        assert Path(members["beta"]).resolve() == (bots_root / "bots" / "beta").resolve()
        group_id = str(payload["group_id"])
        # Second round in the same conversation passes _verify_existing_bot_room.
        res2 = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "team-room",
                "conversation_id": group_id,
                "mentions": ["beta"],
                "prompt": "第二轮只问 beta",
                "wait": True,
                "manager_session_id": "tray-room-cwd",
            },
        )
        assert not res2.is_error, res2.content
    traces = [
        json.loads(line)
        for line in trace_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(traces) == 3
    by_cwd = [Path(t["cwd"]).resolve() for t in traces]
    assert (bots_root / "bots" / "alpha").resolve() in by_cwd
    assert (bots_root / "bots" / "beta").resolve() in by_cwd
    assert by_cwd[-1] == (bots_root / "bots" / "beta").resolve()


@pytest.mark.asyncio
async def test_legacy_group_room_without_cwd_resumes_with_each_seat_moved_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import mcp_bots

    trace_file = _install_bot_fake_claude(tmp_path, monkeypatch)
    data_root, bots_root, _, _ = _setup_bots_fixture(tmp_path, monkeypatch)
    rooms_path = data_root / "bot-rooms.json"
    rooms_doc = json.loads(rooms_path.read_text(encoding="utf-8"))
    team_room = next(room for room in rooms_doc["rooms"] if room["id"] == "team-room")
    external_cwd = team_room.pop("cwd")
    rooms_path.write_text(json.dumps(rooms_doc), encoding="utf-8")
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    args: dict[str, Any] = {
        "room_id": "team-room",
        "all_members": True,
        "wait": True,
        "manager_session_id": "tray-legacy-room",
    }

    def traces() -> list[dict[str, Any]]:
        lines = trace_file.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    async with Client(mcp) as client:
        # Opened before per-seat home dirs: every seat ran in the first bot's dir.
        def first_bot_dir(room: object, bot: object) -> Path:
            return bots_root / "bots" / "alpha"

        with monkeypatch.context() as legacy:
            legacy.setattr(mcp_bots, "_room_seat_cwd", first_bot_dir)
            first = await client.call_tool("run_bot_room", {**args, "prompt": "LEGACY_FIRST"})
            assert not first.is_error, first.content
        group_id = str(_payload(first.structured_content)["group_id"])
        assert {Path(t["cwd"]).resolve() for t in traces()} == {
            (bots_root / "bots" / "alpha").resolve()
        }
        resumed = await client.call_tool(
            "run_bot_room", {**args, "prompt": "AFTER_UPGRADE", "conversation_id": group_id}
        )
        assert not resumed.is_error, resumed.content

        # A room that ran in an external project dir and later dropped it is a real change.
        team_room["cwd"] = external_cwd
        rooms_path.write_text(json.dumps(rooms_doc), encoding="utf-8")
        project = await client.call_tool("run_bot_room", {**args, "prompt": "IN_PROJECT"})
        assert not project.is_error, project.content
        team_room.pop("cwd")
        rooms_path.write_text(json.dumps(rooms_doc), encoding="utf-8")
        changed = await client.call_tool(
            "run_bot_room",
            {
                **args,
                "prompt": "DROPPED_CWD",
                "conversation_id": str(_payload(project.structured_content)["group_id"]),
            },
        )
        assert changed.is_error and "configuration changed" in str(changed.content)

    upgraded = [t for t in traces() if "AFTER_UPGRADE" in t["task"]]
    assert len(upgraded) == 2
    by_cwd = {Path(t["cwd"]).resolve(): t for t in upgraded}
    alpha, beta = (
        by_cwd[(bots_root / "bots" / "alpha").resolve()],
        by_cwd[(bots_root / "bots" / "beta").resolve()],
    )
    # alpha keeps its dir and native session; beta starts afresh at home with the room history.
    assert "--resume=sess-alpha" in alpha["argv"]
    assert not any(arg.startswith("--resume") for arg in beta["argv"])
    assert "LEGACY_FIRST" in beta["task"]
    assert not any("DROPPED_CWD" in t["task"] for t in traces())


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


@pytest.mark.asyncio
async def test_legacy_group_room_migration_checks_owner_and_preserves_concurrent_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import mcp_bots
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager
    from agentnave.host import Host
    from agentnave.store import RoundRecord, SeatRunRecord, SessionRecord

    _install_bot_fake_claude(tmp_path, monkeypatch)
    data_root, bots_root, _, _ = _setup_bots_fixture(tmp_path, monkeypatch)
    rooms_path = data_root / "bot-rooms.json"
    rooms_doc = json.loads(rooms_path.read_text(encoding="utf-8"))
    next(room for room in rooms_doc["rooms"] if room["id"] == "team-room").pop("cwd")
    rooms_path.write_text(json.dumps(rooms_doc), encoding="utf-8")
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")

    first = Conversations(InvocationManager(), data_root, host=Host("claude", "env"))
    room, bots = mcp_bots._resolve_room_and_bots("team-room", data_root)  # pyright: ignore[reportPrivateUsage]

    def first_bot_dir(_room: object, _bot: object) -> Path:
        return bots_root / "bots" / "alpha"

    with monkeypatch.context() as legacy:
        legacy.setattr(mcp_bots, "_room_seat_cwd", first_bot_dir)
        group_id, _ = mcp_bots._open_bot_room_show(first, room, bots, "owner-room")  # pyright: ignore[reportPrivateUsage]
    # Simulate an unrecovered crashed round on disk so record.acquire() would persist recovery
    # if a foreign caller were allowed to take the write lock before ownership validation.
    with first._writing(group_id) as record:  # pyright: ignore[reportPrivateUsage]
        record.state.sessions["alpha"] = SessionRecord(session_id="orig-alpha", cursor=5)
        record.state.sessions["beta"] = SessionRecord(session_id="orig-beta", cursor=5)
        record.state.rounds.append(
            RoundRecord(
                id="crashed-round",
                number=1,
                order="parallel",
                status="running",
                seats=[SeatRunRecord(seat_id="beta", status="running")],
            )
        )
        first._persist(record)  # pyright: ignore[reportPrivateUsage]

    before, rev_before = first.db.load(group_id)
    async with Client(mcp) as client:
        rejected = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "team-room",
                "mentions": ["beta"],
                "prompt": "unauthorized probe",
                "conversation_id": group_id,
                "manager_session_id": "different-workspace",
            },
        )
    assert rejected.is_error
    after, rev_after = first.db.load(group_id)
    assert (rev_after, after.sessions, after.rounds[0].status) == (
        rev_before,
        before.sessions,
        "running",
    )

    # A stale second server that still holds the pre-migration snapshot in memory must not
    # overwrite a seat already migrated by the first server.
    stale = Conversations(InvocationManager(), data_root, host=Host("claude", "env"))
    stale.scan()
    mcp_bots._verify_existing_bot_room(  # pyright: ignore[reportPrivateUsage]
        first, group_id, room, bots, ["beta"], manager_session_id="owner-room"
    )
    with first._writing(group_id) as record:  # pyright: ignore[reportPrivateUsage]
        assert record.state.sessions["alpha"].session_id == "orig-alpha"
        assert record.state.sessions["beta"].session_id is None
        record.state.sessions["beta"] = SessionRecord(session_id="new-beta", cursor=7)
        first._persist(record)  # pyright: ignore[reportPrivateUsage]
    mcp_bots._verify_existing_bot_room(  # pyright: ignore[reportPrivateUsage]
        stale, group_id, room, bots, ["beta"], manager_session_id="owner-room"
    )
    persisted, _ = first.db.load(group_id)
    assert persisted.sessions["beta"] == SessionRecord(session_id="new-beta", cursor=7)


@pytest.mark.asyncio
async def test_bot_room_does_not_retain_blank_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager

    _install_bot_fake_claude(tmp_path, monkeypatch)
    data_root, _, _, _ = _setup_bots_fixture(tmp_path, monkeypatch)
    script = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    script.write_text(
        script.read_text(encoding="utf-8").replace(
            "sess = 'sess-alpha' if alpha else 'sess-beta'",
            "sess = '   '",
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    async with Client(mcp) as client:
        res = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-alpha",
                "prompt": "blank session probe",
                "wait": True,
                "manager_session_id": "room-blank-probe",
            },
        )
        assert not res.is_error, res.content
        group_id = str(_payload(res.structured_content)["group_id"])
    state, _ = Conversations(InvocationManager(), data_root).db.load(group_id)
    assert state.sessions["alpha"].session_id is None
    assert state.sessions["alpha"].cursor == 0


@pytest.mark.asyncio
async def test_steward_excluded_from_start_bot_and_list_members_and_disabled_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_bot_fake_claude(tmp_path, monkeypatch)
    data_dir, bots_root, _clean_dir, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    steward_dir = bots_root / "bots" / "steward"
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

    # Steward + alpha -> start_bot & list_members only expose alpha; direct start_bot(steward) fails.
    alpha_entry = {
        "id": "alpha",
        "name": "架构师",
        "description": "负责架构",
        "provider": "claude",
        "account": "claude-clean",
        "model": "claude-sonnet-4-6",
    }
    (data_dir / "bots.json").write_text(
        json.dumps({"version": 1, "steward_enabled": True, "bots": [steward_entry, alpha_entry]}),
        encoding="utf-8",
    )
    async with Client(mcp) as client:
        tools = await client.list_tools()
        start_bot_tool = next(tool for tool in tools.tools if tool.name == "start_bot")
        assert start_bot_tool.input_schema["properties"]["bot"]["enum"] == ["alpha"]
        listed = await client.call_tool("list_members", {})
        assert [b["id"] for b in _payload(listed.structured_content)["bots"]] == ["alpha"]
        err = await client.call_tool(
            "start_bot",
            {
                "bot": "steward",
                "prompt": "hi",
                "cwd": str(work_dir),
                "manager_session_id": "boss-1",
            },
        )
        assert err.is_error

    # Disabled steward cannot run in its direct room.
    (data_dir / "bots.json").write_text(
        json.dumps({"version": 1, "steward_enabled": False, "bots": [steward_entry]}),
        encoding="utf-8",
    )
    (data_dir / "bot-rooms.json").write_text(
        json.dumps(
            {
                "version": 1,
                "rooms": [
                    {
                        "id": "dm-steward",
                        "kind": "direct",
                        "title": "总管",
                        "bots": ["steward"],
                        "cwd": str(work_dir),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    async with Client(mcp) as client:
        disabled_res = await client.call_tool(
            "run_bot_room",
            {
                "room_id": "dm-steward",
                "prompt": "帮我建一个 bot",
                "manager_session_id": "tray-1",
            },
        )
        assert disabled_res.is_error
        # Nor through the memory center.
        dream_res = await client.call_tool(
            "bot_memory_action",
            {"action": "start_dream", "bot": "steward", "manager_session_id": "tray-1"},
        )
        assert dream_res.is_error


@pytest.mark.asyncio
async def test_steward_propose_bot_sidecar_validation_and_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.collab.sidecar import ENV_AUTH, SidecarError
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager
    from agentnave.group import GroupSeat
    from agentnave.store import BOT_ROOM_HOST

    data_dir, bots_root, _clean_dir, work_dir = _setup_bots_fixture(tmp_path, monkeypatch)
    steward_dir = bots_root / "bots" / "steward"
    steward_dir.mkdir(parents=True)
    bots_doc = json.loads((data_dir / "bots.json").read_text(encoding="utf-8"))
    bots_doc["bots"].insert(
        0,
        {
            "id": "steward",
            "name": "总管",
            "description": "引导建 Bot",
            "provider": "claude",
            "account": "claude-clean",
            "model": "claude-sonnet-4-6",
        },
    )
    (data_dir / "bots.json").write_text(json.dumps(bots_doc), encoding="utf-8")

    convs = Conversations(InvocationManager(), data_dir)
    try:
        record = convs.open_show(
            "总管",
            work_dir,
            [
                GroupSeat(
                    id="steward",
                    provider="claude",
                    provider_options={"model": "claude-sonnet-4-6"},
                    cwd=work_dir,
                    role="总管",
                    access="read",
                    account="claude-clean",
                    bot_id="steward",
                    bot_dir=str(steward_dir),
                    room_id="dm-steward",
                )
            ],
            review=False,
            isolated=False,
            manager_session_id="tray-steward",
            host=BOT_ROOM_HOST,
        )
        conv_id = record.state.id

        # Non-steward binding is refused with 403.
        other_env = await convs.collab.register_worker_channel(
            invocation_id="inv-other",
            workspace_id="ws-1",
            conversation_id=conv_id,
            allow_propose_bot=False,
        )
        with pytest.raises(SidecarError) as exc_info:
            await convs.collab.sidecar.dispatch_action(
                "inv-other",
                other_env[ENV_AUTH],
                {
                    "action": "propose-bot",
                    "id": "reviewer",
                    "name": "评审员",
                    "description": "做代码评审",
                },
            )
        assert exc_info.value.status == 403

        # Steward binding validates duplicate id, reserved id, invalid account, and persists valid offer.
        steward_env = await convs.collab.register_worker_channel(
            invocation_id="inv-steward",
            workspace_id="ws-1",
            conversation_id=conv_id,
            allow_propose_bot=True,
        )
        token = steward_env[ENV_AUTH]

        with pytest.raises(SidecarError) as dup_exc:
            await convs.collab.sidecar.dispatch_action(
                "inv-steward",
                token,
                {
                    "action": "propose-bot",
                    "id": "alpha",
                    "name": "重名",
                    "description": "重名测试",
                },
            )
        assert dup_exc.value.code == "bot_id_taken"

        with pytest.raises(SidecarError) as res_exc:
            await convs.collab.sidecar.dispatch_action(
                "inv-steward",
                token,
                {
                    "action": "propose-bot",
                    "id": "steward",
                    "name": "保留字",
                    "description": "保留字测试",
                },
            )
        assert res_exc.value.status == 400

        with pytest.raises(SidecarError) as acc_exc:
            await convs.collab.sidecar.dispatch_action(
                "inv-steward",
                token,
                {
                    "action": "propose-bot",
                    "id": "reviewer",
                    "name": "评审员",
                    "description": "做代码评审",
                    "provider": "claude",
                    "account": "missing-clean",
                },
            )
        assert acc_exc.value.code == "invalid_account"

        ok = await convs.collab.sidecar.dispatch_action(
            "inv-steward",
            token,
            {
                "action": "propose-bot",
                "id": "reviewer",
                "name": "评审员",
                "description": "专注代码评审",
                "persona": "严格审查边界条件。",
                "provider": "claude",
                "account": "claude-clean",
                "model": "claude-sonnet-4-6",
            },
        )
        assert ok["ok"] is True
        offer_id = str(ok["offer_id"])
        assert offer_id

        # Persisted in SQLite room entries without volatile in-process state.
        persisted, _ = convs.db.load(conv_id)
        offer_entries = [e for e in persisted.entries if e.kind == "bot_offer"]
        assert len(offer_entries) == 1
        assert offer_entries[0].bot_offer is not None
        assert offer_entries[0].bot_offer["offer_id"] == offer_id
        assert offer_entries[0].bot_offer["id"] == "reviewer"

        # Disabling steward blocks further propose-bot calls.
        bots_doc["steward_enabled"] = False
        (data_dir / "bots.json").write_text(json.dumps(bots_doc), encoding="utf-8")
        with pytest.raises(SidecarError) as off_exc:
            await convs.collab.sidecar.dispatch_action(
                "inv-steward",
                token,
                {
                    "action": "propose-bot",
                    "id": "another",
                    "name": "另一个",
                    "description": "关闭后不可提议",
                },
            )
        assert off_exc.value.code == "steward_disabled"
    finally:
        await convs.collab.close()
