"""Phase 2 specialist runtime acceptance and regression tests (ADR-0153)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.client import Client

from agentnave import mcp_runtime
from agentnave.adapters import codex as codex_adapter
from agentnave.adapters.base import AdapterHooks
from agentnave.bot_memory import list_log_facts
from agentnave.bot_seats import resolve_bot_execution_target
from agentnave.bots import (
    BotConfig,
    BotsFile,
    build_bot_context,
    general_memory_authorized,
    read_bot_persona,
)
from agentnave.core import SUBAGENT_INSTRUCTIONS, TASK_SEPARATOR
from agentnave.host import Host
from agentnave.mcp_server import mcp


def _payload(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value)


def _assert_wait_succeeded(data: dict[str, Any]) -> None:
    wait_block = _payload(data.get("wait") or {})
    updates = cast(list[dict[str, Any]], wait_block.get("updates") or [])
    assert updates, f"expected wait updates, got: {data}"
    assert updates[0]["status"] == "succeeded", f"invocation did not succeed: {updates[0]}"


def _install_fake_claude_and_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install fake claude and codex executables that record config dirs, prompts, and recall."""
    trace_file = tmp_path / "phase2_traces.jsonl"

    claude = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    claude.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, subprocess, sys\n"
        "prompt = sys.stdin.buffer.read().decode('utf-8')\n"
        f"assert prompt.startswith({SUBAGENT_INSTRUCTIONS!r})\n"
        f"head, task = prompt.split({TASK_SEPARATOR!r}, 1)\n"
        "recall_out = None\n"
        "if 'DO_RECALL:' in task:\n"
        "    query = task.split('DO_RECALL:', 1)[1].strip().split()[0]\n"
        "    proc = subprocess.run(\n"
        "        [sys.executable, '-m', 'agentnave.collab.worker_cli', 'recall-memory', '--query', query],\n"
        "        capture_output=True, text=True, encoding='utf-8', errors='replace',\n"
        "        env={**os.environ, 'PYTHONUTF8': '1'}, check=False,\n"
        "    )\n"
        "    recall_out = proc.stdout.strip()\n"
        "rec = {\n"
        "    'provider': 'claude',\n"
        "    'config_dir': os.environ.get('CLAUDE_CONFIG_DIR'),\n"
        "    'head': head,\n"
        "    'task': task,\n"
        "    'argv': sys.argv[1:],\n"
        "    'recall': recall_out,\n"
        "}\n"
        f"with open({str(trace_file)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(rec, ensure_ascii=False) + '\\n')\n"
        "if 'SAVE_FACT:' in task:\n"
        "    fact = task.split('SAVE_FACT:', 1)[1].strip().splitlines()[0]\n"
        "    reply = f'## Summary\\n记忆：{fact}\\n已完成。'\n"
        "elif '<memory_import_instructions>' in task:\n"
        "    reply = '## Summary\\n记忆[档案]：导入的专家原则\\n记忆：导入的专项经验\\n'\n"
        "else:\n"
        "    reply = f'CLAUDE_OK:{recall_out or task.strip()}'\n"
        "sess = 'sess-claude-' + ('video-gen' if 'GEN_TURN' in task else 'video' if 'VIDEO_PERSONA' in head else 'qa')\n"
        "sys.stdout.buffer.write((json.dumps({'type': 'result', 'result': reply, 'session_id': sess, "
        "'num_turns': 1, 'is_error': False}, ensure_ascii=False) + '\\n').encode('utf-8'))\n"
        "sys.stdout.buffer.flush()\n",
        encoding="utf-8",
    )
    claude.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "claude.cmd").write_text(
            f'@"{sys.executable}" "%~dp0claude.py" %*\n', encoding="utf-8"
        )

    codex = tmp_path / ("codex.py" if os.name == "nt" else "codex")
    codex.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "def out(value):\n"
        "    sys.stdout.buffer.write((json.dumps(value, ensure_ascii=False) + '\\n').encode('utf-8'))\n"
        "    sys.stdout.buffer.flush()\n"
        "thread = 'sess-codex-1'\n"
        "turns = 0\n"
        "for raw_line in sys.stdin.buffer:\n"
        "    msg = json.loads(raw_line.decode('utf-8'))\n"
        "    method = msg.get('method')\n"
        "    if method == 'initialize':\n"
        "        out({'id': msg['id'], 'result': {}})\n"
        "    elif method == 'thread/start':\n"
        "        params = msg['params']\n"
        "        out({'method': 'thread/started', 'params': {'thread': {'id': thread}}})\n"
        "        out({'id': msg['id'], 'result': {'thread': {'id': thread}, "
        "'approvalPolicy': params.get('approvalPolicy', 'never'), 'approvalsReviewer': 'user'}})\n"
        "    elif method == 'thread/resume':\n"
        "        params = msg['params']\n"
        "        thread = params['threadId']\n"
        "        out({'id': msg['id'], 'result': {'thread': {'id': thread}, "
        "'approvalPolicy': params.get('approvalPolicy', 'never'), 'approvalsReviewer': 'user'}})\n"
        "    elif method == 'turn/start':\n"
        "        turns += 1\n"
        "        turn = f'turn-{turns}'\n"
        "        prompt = msg['params']['input'][0]['text']\n"
        f"        head, task = prompt.split({TASK_SEPARATOR!r}, 1)\n"
        "        rec = {\n"
        "            'provider': 'codex',\n"
        "            'config_dir': os.environ.get('CODEX_HOME'),\n"
        "            'head': head,\n"
        "            'task': task,\n"
        "            'argv': sys.argv[1:],\n"
        "        }\n"
        f"        with open({str(trace_file)!r}, 'a', encoding='utf-8') as f:\n"
        "            f.write(json.dumps(rec, ensure_ascii=False) + '\\n')\n"
        "        out({'id': msg['id'], 'result': {'turn': {'id': turn}}})\n"
        "        out({'method': 'turn/started', 'params': {'threadId': thread, 'turn': {'id': turn}}})\n"
        "        out({'method': 'item/completed', 'params': {'threadId': thread, 'turnId': turn, "
        "'item': {'type': 'agentMessage', 'id': 'final', 'phase': 'final_answer', 'text': 'CODEX_OK'}}})\n"
        "        out({'method': 'turn/completed', 'params': {'threadId': thread, 'turn': {'id': turn, 'status': 'completed'}}})\n",
        encoding="utf-8",
    )
    codex.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "codex.cmd").write_text(
            f'@"{sys.executable}" "%~dp0codex.py" %*\n', encoding="utf-8"
        )

    monkeypatch.setattr(codex_adapter, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex_adapter, "_WINDOWS_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    def _installed(_self: object) -> bool:
        return True

    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)
    return trace_file


def _read_traces(trace_file: Path) -> list[dict[str, Any]]:
    if not trace_file.is_file():
        return []
    return [
        json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line
    ]


def test_bots_schema_v1_strict_and_v2_decoupled() -> None:
    # v1 strictly rejects missing provider/account/model.
    with pytest.raises(ValueError, match="v1"):
        BotsFile.model_validate(
            {"version": 1, "bots": [{"id": "video", "description": "视频制作"}]}
        )

    # v2 accepts omitted or null provider/account/model/effort and preserves legacy fields.
    doc = BotsFile.model_validate(
        {
            "version": 2,
            "bots": [
                {"id": "video", "name": "视频制作师", "description": "视频制作"},
                {
                    "id": "qa",
                    "description": "测试",
                    "provider": None,
                    "account": None,
                    "model": None,
                    "effort": None,
                },
                {
                    "id": "legacy",
                    "description": "旧员工",
                    "provider": "claude",
                    "account": "claude-clean",
                    "model": "sonnet",
                    "effort": "high",
                },
            ],
        }
    )
    assert doc.version == 2
    assert doc.bots[0].legacy_binding() is None
    assert doc.bots[1].legacy_binding() is None
    assert doc.bots[2].legacy_binding() == ("claude", "claude-clean", "sonnet", "high")

    # Persistent `seat` field is forbidden.
    with pytest.raises(ValueError):
        BotsFile.model_validate(
            {
                "version": 2,
                "bots": [{"id": "video", "description": "视频制作", "seat": "code-hard"}],
            }
        )


def test_persona_prefers_persona_md_and_falls_back_only_to_original_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    # 1) Legacy claude bot without PERSONA.md falls back to CLAUDE.md, never AGENTS.md.
    legacy_dir = tmp_path / ".agentnave-bots" / "legacy"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "CLAUDE.md").write_text("OLD_CLAUDE_PERSONA", encoding="utf-8")
    (legacy_dir / "AGENTS.md").write_text("WRONG_CODEX_PERSONA", encoding="utf-8")
    legacy_bot = BotConfig(
        id="legacy",
        description="旧员工",
        provider="claude",
        account="claude-clean",
        model="sonnet",
    )
    assert read_bot_persona(legacy_bot, legacy_persona_filename="CLAUDE.md") == "OLD_CLAUDE_PERSONA"

    # Once PERSONA.md exists, it takes precedence over CLAUDE.md.
    (legacy_dir / "PERSONA.md").write_text("NEW_SHARED_PERSONA", encoding="utf-8")
    assert read_bot_persona(legacy_bot, legacy_persona_filename="CLAUDE.md") == "NEW_SHARED_PERSONA"

    # 2) Unbound v2 bot without PERSONA.md does not fall back to CLAUDE.md or AGENTS.md.
    unbound_dir = tmp_path / ".agentnave-bots" / "unbound"
    unbound_dir.mkdir(parents=True)
    (unbound_dir / "CLAUDE.md").write_text("IGNORED", encoding="utf-8")
    (unbound_dir / "AGENTS.md").write_text("IGNORED", encoding="utf-8")
    unbound_bot = BotConfig(id="unbound", description="新员工")
    assert read_bot_persona(unbound_bot, legacy_persona_filename=None) == ""


def test_general_memory_authorization_and_context_boundary(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    mem_root = tmp_path / "general-mem"
    mem_root.mkdir()
    (mem_root / "profile.md").write_text("- [stated] Tim [2026-11-28]\n", encoding="utf-8")
    (mem_root / "preferences.md").write_text("- [stated] 先给结论 [2026-11-28]\n", encoding="utf-8")

    (data / "settings.json").write_text(
        json.dumps(
            {
                "version": 1,
                "memory": {"root": str(mem_root), "apps": {"codex": True, "claude": False}},
            }
        ),
        encoding="utf-8",
    )
    # Only explicitly enabled host rows are authorized; unknown app_id and missing rows fail closed.
    assert general_memory_authorized(Host("codex", "env", "codex"), data) is True
    assert general_memory_authorized(Host("claude", "env", "claude"), data) is False
    assert general_memory_authorized(Host("codex", "env", None), data) is False
    assert general_memory_authorized(Host("grok", "env", "grok"), data) is False

    bot = BotConfig(id="video", description="视频制作", dir=str(tmp_path / "bot-home"))
    (tmp_path / "bot-home").mkdir()
    ctx_off = build_bot_context(bot, general_memory_root=None)
    assert "general_profile" not in ctx_off and "先给结论" not in ctx_off
    ctx_on = build_bot_context(bot, general_memory_root=mem_root)
    assert "<general_profile>" in ctx_on and "Tim" in ctx_on
    assert "<general_preferences>" in ctx_on and "先给结论" in ctx_on


def test_seat_account_is_used_as_is_and_clean_origin_is_judged_for_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data))

    def _installed(_self: object) -> bool:
        return True

    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)

    clean_c1 = tmp_path / "clean-c1"
    clean_c2 = tmp_path / "clean-c2"
    clean_x1 = tmp_path / "clean-x1"
    for d in (clean_c1, clean_c2, clean_x1):
        d.mkdir()

    (data / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "claude-clean-1",
                        "provider": "claude",
                        "label": "Claude 干净 1",
                        "dir": str(clean_c1),
                        "managed": True,
                        "kind": "clean",
                    },
                    {
                        "id": "claude-clean-2",
                        "provider": "claude",
                        "label": "Claude 干净 2",
                        "dir": str(clean_c2),
                        "managed": True,
                        "kind": "clean",
                    },
                    {
                        "id": "codex-clean-1",
                        "provider": "codex",
                        "label": "Codex 干净",
                        "dir": str(clean_x1),
                        "managed": True,
                        "kind": "clean",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (data / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "decision",
                "apps": {"claude": "decision", "codex": "decision"},
                "host_cli": {"claude": "skip"},
            }
        ),
        encoding="utf-8",
    )
    (data / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": [
                    {
                        "id": "default-account",
                        "role": "默认账号工位",
                        "description": "没有指定账号",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "claude",
                        "model": "sonnet",
                    },
                    {
                        "id": "missing-account",
                        "role": "带备选",
                        "description": "主候选账号已删除",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "claude",
                        "account": "removed",
                        "model": "sonnet",
                        "fallbacks": [{"provider": "codex", "model": "o3"}],
                    },
                    {
                        "id": "explicit-clean-skip",
                        "role": "显式干净受skip约束",
                        "description": "显式指定干净环境",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "claude",
                        "account": "claude-clean-1",
                        "model": "sonnet",
                        "fallbacks": [{"provider": "codex", "model": "o3"}],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    bot = BotConfig(id="video", description="视频制作")
    codex_host = Host("codex", "env", "codex")
    claude_host = Host("claude", "env", "claude")

    # 1) A seat on the default account stays there, however many clean accounts share it.
    picked = resolve_bot_execution_target(
        bot, seat="default-account", host=codex_host, excluded=frozenset(), root=data
    )
    assert (picked.provider, picked.account, picked.account_kind) == ("claude", None, None)

    # 2) An account that is no longer registered never turns into the default one: the seat's
    #    own fallback is used.
    picked = resolve_bot_execution_target(
        bot, seat="missing-account", host=codex_host, excluded=frozenset(), root=data
    )
    assert (picked.provider, picked.account, picked.model) == ("codex", None, "o3")
    assert picked.seat_fallback is not None
    assert "is not registered for claude" in picked.seat_fallback["skipped"][0]["reason"]

    # 3) A clean account is judged by the account it shares (the default claude one): on a claude
    #    host with host_cli='skip' it is skipped, and so is the default account itself.
    picked_skip = resolve_bot_execution_target(
        bot, seat="explicit-clean-skip", host=claude_host, excluded=frozenset(), root=data
    )
    assert (picked_skip.provider, picked_skip.account) == ("codex", None)
    assert picked_skip.seat_fallback is not None
    assert picked_skip.seat_fallback["skipped"][0]["reason"] == "CLI is the host's own CLI"
    with pytest.raises(ValueError, match="CLI is the host's own CLI"):
        resolve_bot_execution_target(
            bot, seat="default-account", host=claude_host, excluded=frozenset(), root=data
        )


@pytest.mark.asyncio
async def test_phase2_mcp_e2e_seats_shared_env_memory_auth_and_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    other_dir = tmp_path / "other-repo"
    other_dir.mkdir()
    # Two Git repositories: v3 experience belongs to the project it was learned in.
    for repo in (work_dir, other_dir):
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.email=t@example.com",
                "-c",
                "user.name=T",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "init",
            ],
            cwd=repo,
            check=True,
        )
    clean_claude = tmp_path / "clean-claude"
    clean_codex = tmp_path / "clean-codex"
    clean_claude.mkdir()
    clean_codex.mkdir()

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    trace_file = _install_fake_claude_and_codex(tmp_path, monkeypatch)

    # General memory root with profile.md, preferences.md, and a searchable page.
    mem_root = tmp_path / ".agentnave-memory"
    mem_root.mkdir()
    (mem_root / "profile.md").write_text("- [stated] Tim [2026-11-28]\n", encoding="utf-8")
    (mem_root / "preferences.md").write_text(
        "- [stated] 回复先给结论 [2026-11-28]\n", encoding="utf-8"
    )
    (mem_root / "life.md").write_text("- [stated] 每周五看周报 [2026-11-28]\n", encoding="utf-8")

    # Two unbound v2 specialists + one legacy bound specialist.
    for bot_id, persona in (
        ("video", "VIDEO_PERSONA: 专注录屏与剪辑"),
        ("qa", "QA_PERSONA: 专注回归测试"),
        ("legacy", "LEGACY_PERSONA"),
    ):
        home = tmp_path / ".agentnave-bots" / bot_id
        home.mkdir(parents=True)
        (home / "PERSONA.md").write_text(persona, encoding="utf-8")
        (home / "PROFILE.md").write_text(f"- {bot_id} 档案\n", encoding="utf-8")

    (data_dir / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "claude-clean",
                        "provider": "claude",
                        "label": "Claude 干净",
                        "dir": str(clean_claude),
                        "managed": True,
                        "kind": "clean",
                    },
                    {
                        "id": "codex-clean",
                        "provider": "codex",
                        "label": "Codex 干净",
                        "dir": str(clean_codex),
                        "managed": True,
                        "kind": "clean",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "bots.json").write_text(
        json.dumps(
            {
                "version": 3,
                "root": str(tmp_path / ".agentnave-bots"),
                "bots": [
                    {"id": "video", "name": "视频制作师", "description": "做宣传片"},
                    {"id": "qa", "name": "测试专家", "description": "做回归"},
                    {
                        "id": "legacy",
                        "name": "旧员工",
                        "description": "保留旧绑定",
                        "provider": "claude",
                        "account": "claude-clean",
                        "model": "sonnet",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "decision",
                "apps": {"codex": "decision"},
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": [
                    {
                        "id": "seat-claude",
                        "role": "Claude 工位",
                        "description": "Claude 任务工位",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "claude",
                        "account": "claude-clean",
                        "model": "sonnet",
                    },
                    {
                        "id": "seat-codex",
                        "role": "Codex 工位",
                        "description": "Codex 任务工位",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "codex",
                        "account": "codex-clean",
                        "model": "o3",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    # Start with codex host general memory OFF.
    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "memory": {"root": str(mem_root), "apps": {"codex": False}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    async with Client(mcp) as client:
        # 1) Unbound v2 specialist without seat -> clear prompt to choose a seat.
        missing_seat = await client.call_tool(
            "start_bot",
            {"bot": "video", "prompt": "hi", "cwd": str(work_dir), "manager_session_id": "boss-p2"},
        )
        assert missing_seat.is_error is True
        assert "seat" in str(missing_seat.content).lower()

        # 2) Legacy bound bot without seat -> keeps its legacy binding!
        leg = await client.call_tool(
            "start_bot",
            {
                "bot": "legacy",
                "prompt": "hi legacy",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-p2",
            },
        )
        assert leg.is_error is False
        leg_data = _payload(leg.structured_content)
        assert leg_data["provider"] == "claude" and leg_data["account"] == "claude-clean"

        # 3) Unbound v2 specialist `video` on seat-claude (general memory OFF):
        #    saves a private fact and cannot recall general memory.
        v1 = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "seat-claude",
                "prompt": "SAVE_FACT: 录屏固定使用 60fps\nDO_RECALL: 周报",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-p2",
            },
        )
        assert v1.is_error is False
        v1_data = _payload(v1.structured_content)
        assert v1_data["seat"] == "seat-claude"
        assert v1_data["account"] == "claude-clean"
        assert v1_data["account_kind"] == "clean"
        traces = _read_traces(trace_file)
        assert traces[-1]["config_dir"] == str(clean_claude)
        assert "VIDEO_PERSONA" in traces[-1]["head"]
        assert "QA_PERSONA" not in traces[-1]["head"]
        assert "general_profile" not in traces[-1]["head"]
        assert "回复先给结论" not in traces[-1]["head"]
        # General memory recall must NOT return life.md when host switch is off.
        assert "每周五看周报" not in (traces[-1]["recall"] or "")

        # 4) Second specialist `qa` shares the SAME clean claude environment -> no cross-leakage!
        q1 = await client.call_tool(
            "start_bot",
            {
                "bot": "qa",
                "seat": "seat-claude",
                "prompt": "check qa isolation",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-p2",
            },
        )
        assert q1.is_error is False
        traces = _read_traces(trace_file)
        assert traces[-1]["config_dir"] == str(clean_claude)
        assert "QA_PERSONA" in traces[-1]["head"]
        assert "VIDEO_PERSONA" not in traces[-1]["head"]
        assert "60fps" not in traces[-1]["head"]

        # 5) Switch `video` to seat-codex (different CLI/model) -> preserves persona & 60fps fact!
        before_codex = len(traces)
        v2 = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "seat-codex",
                "prompt": "continue on codex",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-p2",
            },
        )
        assert v2.is_error is False
        v2_data = _payload(v2.structured_content)
        _assert_wait_succeeded(v2_data)
        assert (v2_data["provider"], v2_data["account"], v2_data["seat"]) == (
            "codex",
            "codex-clean",
            "seat-codex",
        )
        traces = _read_traces(trace_file)
        assert len(traces) == before_codex + 1
        assert traces[-1]["provider"] == "codex"
        assert traces[-1]["config_dir"] == str(clean_codex)
        assert "VIDEO_PERSONA" in traces[-1]["head"]
        assert "60fps" in traces[-1]["head"]

        # 6) Enable general memory for codex host -> general profile/preferences & recall open.
        (data_dir / "settings.json").write_text(
            json.dumps({"version": 1, "memory": {"root": str(mem_root), "apps": {"codex": True}}}),
            encoding="utf-8",
        )
        v_gen = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "seat-claude",
                "prompt": "GEN_TURN\nDO_RECALL: 周报",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-gen",
            },
        )
        assert v_gen.is_error is False
        traces = _read_traces(trace_file)
        assert "<general_profile>" in traces[-1]["head"]
        assert "回复先给结论" in traces[-1]["head"]
        assert "每周五看周报" in (traces[-1]["recall"] or "")

        # Cross-provider resume and different-cwd resume are refused.
        cross_prov = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "seat-codex",
                "session_id": "sess-claude-video-gen",
                "prompt": "cross provider",
                "manager_session_id": "boss-gen",
            },
        )
        assert cross_prov.is_error is True
        diff_cwd = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "seat-claude",
                "session_id": "sess-claude-video-gen",
                "cwd": str(other_dir),
                "prompt": "different project",
                "manager_session_id": "boss-gen",
            },
        )
        assert diff_cwd.is_error is True

        # Tightening general memory authorization (True -> False) refuses resuming that session!
        (data_dir / "settings.json").write_text(
            json.dumps({"version": 1, "memory": {"root": str(mem_root), "apps": {"codex": False}}}),
            encoding="utf-8",
        )
        tightened = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "seat-claude",
                "session_id": "sess-claude-video-gen",
                "prompt": "resume after revoke",
                "manager_session_id": "boss-gen",
            },
        )
        assert tightened.is_error is True
        assert "general memory" in str(tightened.content).lower()

        # 7) Tray private start_import for unbound v2 specialist requires seat, succeeds with seat.
        monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
        imp_no_seat = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "video",
                "raw_text": "- [2026-12-01] 剪辑输出 MP4",
                "manager_session_id": "tray-p2",
            },
        )
        assert imp_no_seat.is_error is True
        imp_ok = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "video",
                "seat": "seat-claude",
                "raw_text": "- [2026-12-01] 剪辑输出 MP4",
                "wait": True,
                "manager_session_id": "tray-p2",
            },
        )
        assert imp_ok.is_error is False
        assert any(
            "导入的专项经验" in f["text"]
            for f in list_log_facts(tmp_path / ".agentnave-bots" / "video")
        )

        # 8) Delete the accounts the seats name: archives remain readable, execution blocks and
        #    never falls back to the default account.
        (data_dir / "accounts.json").write_text(
            json.dumps({"version": 1, "accounts": []}), encoding="utf-8"
        )
        ov = await client.call_tool("bot_memory_action", {"action": "overview", "bot": "video"})
        assert ov.is_error is False
        assert _payload(ov.structured_content)["bot"] == "video"
        members = _payload((await client.call_tool("list_members", {})).structured_content)
        assert {item["id"] for item in members["bots"]} == {"video", "qa", "legacy"}
        blocked = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "seat-claude",
                "prompt": "no clean env",
                "cwd": str(work_dir),
                "manager_session_id": "boss-p2",
            },
        )
        assert blocked.is_error is True
        assert "is not registered for claude" in str(blocked.content)

        # 9) Capability evidence: list_invocations exposes integer bots_version == 3.
        inv_res = await client.call_tool("list_invocations", {})
        inv_data = _payload(inv_res.structured_content)
        assert inv_data["bots_version"] == 3
        assert type(inv_data["bots_version"]) is int


def test_t3_main_exemption_and_named_host_explicit_clean_shares_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.t3 import reset_t3_mode_cache

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data))

    def _installed(_self: object) -> bool:
        return True

    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)

    named_a1 = tmp_path / "claude-a1"
    clean_default = tmp_path / "claude-clean-default"
    clean_a1 = tmp_path / "claude-clean-a1"
    for d in (named_a1, clean_default, clean_a1):
        d.mkdir()

    (data / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "a1",
                        "provider": "claude",
                        "label": "Claude A1",
                        "dir": str(named_a1),
                        "managed": True,
                    },
                    {
                        "id": "clean-default",
                        "provider": "claude",
                        "label": "Claude Default Clean",
                        "dir": str(clean_default),
                        "managed": True,
                        "kind": "clean",
                    },
                    {
                        "id": "clean-a1",
                        "provider": "claude",
                        "label": "Claude A1 Clean",
                        "dir": str(clean_a1),
                        "managed": True,
                        "kind": "clean",
                        "shares": "a1",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (data / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "decision",
                "apps": {"claude@a1": "decision", "claude": "decision"},
                "host_cli": {"claude@a1": "skip", "claude": "skip"},
            }
        ),
        encoding="utf-8",
    )
    (data / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": [
                    {
                        "id": "seat-clean-default",
                        "role": "默认源干净工位",
                        "description": "显式指向 shares=None 的干净环境",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "claude",
                        "account": "clean-default",
                        "model": "sonnet",
                    },
                    {
                        "id": "seat-clean-a1",
                        "role": "A1源干净工位",
                        "description": "显式指向 shares=a1 的干净环境",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "claude",
                        "account": "clean-a1",
                        "model": "sonnet",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    bot = BotConfig(id="video", description="视频制作")

    # C3: Named host claude@a1 with host_cli=skip:
    # - clean-default (shares=None) has default origin != a1 -> NOT skipped, NOT excluded.
    # - clean-a1 (shares='a1') has origin == a1 -> skipped!
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(named_a1))
    monkeypatch.delenv("AGENTNAVE_T3_MODE", raising=False)
    reset_t3_mode_cache()
    named_host = Host("claude", "env", "claude@a1")
    picked_default = resolve_bot_execution_target(
        bot,
        seat="seat-clean-default",
        host=named_host,
        excluded=frozenset({"claude"}),
        root=data,
    )
    assert (picked_default.provider, picked_default.account) == ("claude", "clean-default")
    with pytest.raises(ValueError, match="CLI is the host's own CLI"):
        resolve_bot_execution_target(
            bot,
            seat="seat-clean-a1",
            host=named_host,
            excluded=frozenset({"claude"}),
            root=data,
        )

    # D2/C2: T3 main thread exempts same-CLI skip AND excluded_providers for host.provider.
    def _t3_main(_host: Host) -> str:
        return "main"

    monkeypatch.setattr("agentnave.bot_seats.current_t3_mode", _t3_main)
    picked_t3 = resolve_bot_execution_target(
        bot,
        seat="seat-clean-a1",
        host=named_host,
        excluded=frozenset({"claude"}),
        root=data,
    )
    assert (picked_t3.provider, picked_t3.account) == ("claude", "clean-a1")


@pytest.mark.asyncio
async def test_legacy_bound_bot_cross_provider_resume_and_queued_continuation_tightening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.models import InvocationResult, InvocationStatus

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    clean_claude = tmp_path / "clean-claude"
    clean_codex = tmp_path / "clean-codex"
    clean_claude.mkdir()
    clean_codex.mkdir()

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    trace_file = _install_fake_claude_and_codex(tmp_path, monkeypatch)

    home = tmp_path / ".agentnave-bots" / "legacy"
    home.mkdir(parents=True)
    (home / "PERSONA.md").write_text("LEGACY_PERSONA", encoding="utf-8")

    (data_dir / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "claude-clean",
                        "provider": "claude",
                        "label": "Claude 干净",
                        "dir": str(clean_claude),
                        "managed": True,
                        "kind": "clean",
                    },
                    {
                        "id": "codex-clean",
                        "provider": "codex",
                        "label": "Codex 干净",
                        "dir": str(clean_codex),
                        "managed": True,
                        "kind": "clean",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "bots.json").write_text(
        json.dumps(
            {
                "version": 2,
                "bots": [
                    {
                        "id": "legacy",
                        "name": "旧员工",
                        "description": "保留旧绑定",
                        "provider": "claude",
                        "account": "claude-clean",
                        "model": "sonnet",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": "decision", "apps": {"codex": "decision"}}),
        encoding="utf-8",
    )
    (data_dir / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": [
                    {
                        "id": "seat-codex",
                        "role": "Codex 工位",
                        "description": "Codex 工位",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "codex",
                        "account": "codex-clean",
                        "model": "o3",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "memory": {"apps": {"codex": False}}}), encoding="utf-8"
    )
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    async with Client(mcp) as client:
        # D3: Legacy claude-bound bot starts on seat-codex, then resumes WITHOUT seat.
        first = await client.call_tool(
            "start_bot",
            {
                "bot": "legacy",
                "seat": "seat-codex",
                "prompt": "turn 1 on codex",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-d3",
            },
        )
        assert first.is_error is False
        first_data = _payload(first.structured_content)
        _assert_wait_succeeded(first_data)
        assert first_data["provider"] == "codex"
        inv_id = str(first_data["invocation_id"])
        conv_id = str(first_data["conversation_id"])

        resumed = await client.call_tool(
            "start_bot",
            {
                "bot": "legacy",
                "session_id": "sess-codex-1",
                "prompt": "turn 2 without seat",
                "wait": True,
                "manager_session_id": "boss-d3",
            },
        )
        assert resumed.is_error is False
        resumed_data = _payload(resumed.structured_content)
        _assert_wait_succeeded(resumed_data)
        assert (resumed_data["provider"], resumed_data["account"]) == ("codex", "codex-clean")
        traces = _read_traces(trace_file)
        assert len(traces) == 2
        assert traces[-1]["provider"] == "codex"
        assert traces[-1]["config_dir"] == str(clean_codex)

        # S1: A legacy task with bot_general_memory=None must conservatively refuse queued
        # continuation when the current host does not authorize general memory.
        from agentnave.conversations import Conversations
        from agentnave.core import InvocationManager

        convs = Conversations(InvocationManager(), data_dir, host=Host("codex", "env", "codex"))
        try:
            record = convs.load(conv_id)
            assert record is not None
            task = record.state.tasks[0]
            task.bot_general_memory = None
            convs.task_invocations[inv_id] = (conv_id, task.id)
            convs.collab.queue.enqueue(
                invocation_id=inv_id,
                workspace_id=record.state.manager_session or "",
                manager_session_id="boss-d3",
                message="queued turn after legacy session",
                authorized_by="boss",
                source="queue",
            )
            await convs.collab.on_task_settled(
                record,
                task,
                inv_id,
                InvocationResult(
                    provider="codex",
                    status=InvocationStatus.SUCCEEDED,
                    output="done",
                    session_id="sess-codex-1",
                    duration_ms=1,
                ),
            )
            assert inv_id not in convs.collab.continuations
            voided = convs.collab.queue.take_voided(inv_id)
            assert voided and "general memory" in str(voided[0].get("reason", "")).lower()
        finally:
            await convs.collab.close()


@pytest.mark.asyncio
async def test_tray_private_import_seat_lookup_order_compat_and_public_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    clean_claude = tmp_path / "clean-claude"
    clean_codex = tmp_path / "clean-codex"
    clean_claude.mkdir()
    clean_codex.mkdir()

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    _install_fake_claude_and_codex(tmp_path, monkeypatch)

    home = tmp_path / ".agentnave-bots" / "video"
    home.mkdir(parents=True)
    (home / "PERSONA.md").write_text("VIDEO_PERSONA", encoding="utf-8")

    (data_dir / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "claude-clean",
                        "provider": "claude",
                        "label": "Claude 干净",
                        "dir": str(clean_claude),
                        "managed": True,
                        "kind": "clean",
                    },
                    {
                        "id": "codex-clean",
                        "provider": "codex",
                        "label": "Codex 干净",
                        "dir": str(clean_codex),
                        "managed": True,
                        "kind": "clean",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "bots.json").write_text(
        json.dumps(
            {
                "version": 3,
                "root": str(tmp_path / ".agentnave-bots"),
                "bots": [{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
            }
        ),
        encoding="utf-8",
    )
    # seats.json defines `custom-codex` (codex), `custom-claude` (claude), and `image-generator`.
    (data_dir / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": [
                    *[
                        {
                            "id": f"worker-{level}",
                            "kind": "worker",
                            "role": "通用执行",
                            "description": "写代码",
                            "access": "write",
                            "difficulty": level,
                            "provider": "claude",
                            "account": "claude-clean",
                            "model": "sonnet",
                        }
                        for level in ("easy", "hard")
                    ],
                    {
                        "id": "custom-codex",
                        "role": "自定义 Codex",
                        "description": "自定义 Codex 工位",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "codex",
                        "account": "codex-clean",
                        "model": "o3",
                    },
                    {
                        "id": "custom-claude",
                        "role": "自定义 Claude",
                        "description": "自定义席位",
                        "kind": "custom",
                        "difficulty": "easy",
                        "access": "read",
                        "provider": "claude",
                        "account": "claude-clean",
                        "model": "sonnet",
                    },
                    {
                        "id": "image-generator",
                        "role": "生图",
                        "description": "图片生成",
                        "kind": "image",
                        "access": "write",
                        "provider": "claude",
                        "account": "claude-clean",
                        "model": "sonnet",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    # Legacy orchestration.json WITHOUT effective_apps (uses old preset="parallel"):
    # Old task bindings are ignored even with the legacy preset.
    (data_dir / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "parallel",
                "enabled_roles": ["worker"],
                "worker": {
                    "easy": {"provider": "claude", "model": "sonnet"},
                    "hard": {"provider": "claude", "model": "sonnet"},
                },
            }
        ),
        encoding="utf-8",
    )
    # Legacy review.json (no review-slots.json) provides `review-main` via compatibility layer.
    (data_dir / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {"correctness-reviewer": {"provider": "claude", "model": "sonnet"}},
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")

    async with Client(mcp) as client:
        # 1) Legacy preset="parallel" without effective_apps: tray import still resolves
        #    custom and group cards in seats.json, and legacy review.json (`review-main`).
        for seat_id, expected_provider in (
            ("custom-claude", "claude"),
            ("worker-easy", "claude"),
            ("review-main", "claude"),
        ):
            res = await client.call_tool(
                "bot_memory_action",
                {
                    "action": "start_import",
                    "bot": "video",
                    "seat": seat_id,
                    "raw_text": "- [2026-12-01] 导入测试",
                    "wait": True,
                    "manager_session_id": f"tray-{seat_id}",
                },
            )
            assert res.is_error is False, f"{seat_id}: {res.content}"
            data = _payload(res.structured_content)
            _assert_wait_succeeded(data)
            assert data["provider"] == expected_provider

        # 2) Legacy preset="decision" without effective_apps: tray import still resolves the group card.
        (data_dir / "orchestration.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "preset": "decision",
                    "enabled_roles": ["worker"],
                    "worker": {
                        "easy": {"provider": "claude", "model": "sonnet"},
                        "hard": {"provider": "claude", "model": "sonnet"},
                    },
                }
            ),
            encoding="utf-8",
        )
        res_orch = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "video",
                "seat": "worker-easy",
                "raw_text": "- [2026-12-01] 导入测试",
                "wait": True,
                "manager_session_id": "tray-orch-decision",
            },
        )
        assert res_orch.is_error is False
        _assert_wait_succeeded(_payload(res_orch.structured_content))

        # 3) Resolve a custom Codex seat from the same catalog.
        res_codex = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "video",
                "seat": "custom-codex",
                "raw_text": "- [2026-12-01] 导入测试",
                "wait": True,
                "manager_session_id": "tray-codex",
            },
        )
        assert res_codex.is_error is False
        codex_data = _payload(res_codex.structured_content)
        _assert_wait_succeeded(codex_data)
        assert codex_data["provider"] == "codex" and codex_data["account"] == "codex-clean"

        # 4) Image seat is refused for memory import.
        res_img = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "video",
                "seat": "image-generator",
                "raw_text": "- [2026-12-01] 导入测试",
                "manager_session_id": "tray-img",
            },
        )
        assert res_img.is_error is True
        assert "image seat" in str(res_img.content).lower()

        # 5) If `custom-codex` loses its clean account, tray import MUST fail explicitly and
        #    never implicitly re-select another seat or personal directory.
        (data_dir / "accounts.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "accounts": [
                        {
                            "id": "claude-clean",
                            "provider": "claude",
                            "label": "Claude 干净",
                            "dir": str(clean_claude),
                            "managed": True,
                            "kind": "clean",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        res_no_implicit = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "video",
                "seat": "custom-codex",
                "raw_text": "- [2026-12-01] 导入测试",
                "manager_session_id": "tray-no-implicit",
            },
        )
        assert res_no_implicit.is_error is True
        assert "is not registered for codex" in str(res_no_implicit.content)

        # Both public and tray clients now resolve the group card in seats.json.
        monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", raising=False)
        monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
        public = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "worker-easy",
                "prompt": "public call with legacy preset",
                "wait": True,
                "cwd": str(work_dir),
                "manager_session_id": "boss-public",
            },
        )
        assert not public.is_error, public.content
        _assert_wait_succeeded(_payload(public.structured_content))


def test_local_seat_cli_only_validation_consistent_for_tray_import_and_non_orchestrated_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1 regression: discussion-confirmed CLI works for tray_import and non-orchestrated/T3 hosts
    when orchestration.json has effective_apps, while App-disabled CLIs stay refused."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    clean_claude = tmp_path / "clean-claude"
    clean_codex = tmp_path / "clean-codex"
    clean_ag = tmp_path / "clean-ag"
    clean_claude.mkdir()
    clean_codex.mkdir()
    clean_ag.mkdir()

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    _install_fake_claude_and_codex(tmp_path, monkeypatch)

    (data_dir / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "claude-clean",
                        "provider": "claude",
                        "label": "Claude 干净",
                        "dir": str(clean_claude),
                        "managed": True,
                        "kind": "clean",
                    },
                    {
                        "id": "codex-clean",
                        "provider": "codex",
                        "label": "Codex 干净",
                        "dir": str(clean_codex),
                        "managed": True,
                        "kind": "clean",
                    },
                    {
                        "id": "ag-clean",
                        "provider": "antigravity",
                        "label": "AG 干净",
                        "dir": str(clean_ag),
                        "managed": True,
                        "kind": "clean",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    # codex is confirmed only in `discussion` (not `task`); claude (cross-platform clean CLI) is
    # disabled in both `task` and `discussion` so the disabled-CLI check runs identically on Windows.
    (data_dir / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {"models": {"sonnet": {}}},
                    "codex": {"models": {"o3": {}}},
                },
                "modes": {
                    "task": {},
                    "discussion": {
                        "codex": {"models": ["o3"]},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "decision",
                "effective_apps": {"pi": "decision", "codex": "off", "grok": "off"},
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": [
                    {
                        "id": "seat-codex",
                        "role": "Codex 工位",
                        "description": "讨论确认的 CLI",
                        "kind": "custom",
                        "difficulty": "hard",
                        "access": "write",
                        "provider": "codex",
                        "account": "codex-clean",
                        "model": "o3",
                    },
                    {
                        "id": "seat-disabled",
                        "role": "禁用 CLI 工位",
                        "description": "App 禁用的 CLI",
                        "kind": "custom",
                        "difficulty": "easy",
                        "access": "read",
                        "provider": "claude",
                        "account": "claude-clean",
                        "model": "sonnet",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    from agentnave.t3 import reset_t3_mode_cache

    bot = BotConfig(id="video", name="视频制作师", description="做宣传片")
    orchestrated_host = Host("pi", "env", "pi")
    plain_off_host = Host("grok", "env", "grok")
    t3_host = Host("codex", "env", "codex")

    monkeypatch.delenv("T3CODE_THREAD_ID", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    reset_t3_mode_cache()
    try:
        # 1) Tray private import (`Host()` without app_id) resolves discussion-confirmed CLI.
        tray_target = resolve_bot_execution_target(
            bot,
            seat="seat-codex",
            host=Host(),
            excluded=frozenset(),
            root=data_dir,
            tray_import=True,
        )
        assert tray_target.provider == "codex" and tray_target.account == "codex-clean"

        # 2) Orchestrated host (`effective_apps["claude"] == "decision"`) resolves local seat.
        orch_target = resolve_bot_execution_target(
            bot,
            seat="seat-codex",
            host=orchestrated_host,
            excluded=frozenset(),
            root=data_dir,
        )
        assert orch_target.provider == "codex" and orch_target.account == "codex-clean"

        # 3) Negative regression: ordinary non-orchestrated hosts MUST keep legacy task-mode
        #    restrictions (refusing a CLI only enabled in `modes.discussion`).
        for non_orch_host in (plain_off_host, Host()):
            with pytest.raises(ValueError, match="CLI is disabled in the App"):
                resolve_bot_execution_target(
                    bot,
                    seat="seat-codex",
                    host=non_orch_host,
                    excluded=frozenset(),
                    root=data_dir,
                )

        # 4) Real T3 main-thread detection (`T3CODE_THREAD_ID` without delegated prefix) resolves
        #    local seat even when `effective_apps["codex"] == "off"`.
        monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-1")
        reset_t3_mode_cache()
        t3_target = resolve_bot_execution_target(
            bot,
            seat="seat-codex",
            host=t3_host,
            excluded=frozenset(),
            root=data_dir,
        )
        assert t3_target.provider == "codex" and t3_target.account == "codex-clean"

        # 5) A CLI disabled in the App (neither task nor discussion) remains refused everywhere.
        for host, is_tray in (
            (Host(), True),
            (orchestrated_host, False),
            (t3_host, False),
            (plain_off_host, False),
        ):
            with pytest.raises(ValueError, match="CLI is disabled in the App"):
                resolve_bot_execution_target(
                    bot,
                    seat="seat-disabled",
                    host=host,
                    excluded=frozenset(),
                    root=data_dir,
                    tray_import=is_tray,
                )

        # 6) Legacy mode without `orchestration.json`: ordinary non-T3 host refuses discussion-only
        #    CLI, while tray private import still succeeds.
        monkeypatch.delenv("T3CODE_THREAD_ID", raising=False)
        reset_t3_mode_cache()
        (data_dir / "orchestration.json").unlink()
        with pytest.raises(ValueError, match="CLI is disabled in the App"):
            resolve_bot_execution_target(
                bot,
                seat="seat-codex",
                host=orchestrated_host,
                excluded=frozenset(),
                root=data_dir,
            )
        legacy_tray_target = resolve_bot_execution_target(
            bot,
            seat="seat-codex",
            host=Host(),
            excluded=frozenset(),
            root=data_dir,
            tray_import=True,
        )
        assert (
            legacy_tray_target.provider == "codex" and legacy_tray_target.account == "codex-clean"
        )
    finally:
        reset_t3_mode_cache()
