"""End-to-end tests for general dreaming and the shared dream execution channel (ADR-0152, ADR-0153).

Runs through the real hidden MCP tool `bot_memory_action` with a fake CLI executable, isolated
data/memory roots under `tmp_path`, and an injected fake scorer. Never touches real user data,
real CLIs, or the network.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import time
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.client import Client

from agentnave import bot_projects
from agentnave import dream as dream_mod
from agentnave.adapters.base import AdapterHooks
from agentnave.bots import BotConfig, read_bots
from agentnave.decision_model import Answers, DecisionError, YesNoAnswer
from agentnave.dream import adapt_general_sources, load_dream_skill
from agentnave.general_dream import journal_path
from agentnave.mcp_server import mcp
from agentnave.specialist_dream import finish_specialist_dream, prepare_specialist_dream
from agentnave.transport.sections import MemoryProposal
from agentnave.update_guard import GUARD_FILENAME, GUARD_VERSION

DAY = "2026-12-14"


def _payload(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value)


def _always_installed(_self: object) -> bool:
    return True


def _never_installed(_self: object) -> bool:
    return False


def _patch_sources(monkeypatch: pytest.MonkeyPatch, sources: list[dict[str, object]]) -> None:
    def _fake_sources(_root: Path, _day: object, **_kwargs: object) -> list[dict[str, object]]:
        return list(sources)

    monkeypatch.setattr(dream_mod, "dream_sources", _fake_sources)


def _install_fake_dream_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Install a fake claude CLI that edits the staging cwd according to a control file."""
    trace_file = tmp_path / "dream-cli-trace.jsonl"
    mode_file = tmp_path / "dream-cli-mode.json"
    mode_file.write_text(json.dumps({"mode": "append_work"}), encoding="utf-8")

    script = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "prompt = sys.stdin.buffer.read().decode('utf-8')\n"
        "cwd = Path.cwd()\n"
        f"mode_doc = json.loads(Path({str(mode_file)!r}).read_text(encoding='utf-8'))\n"
        "mode = mode_doc.get('mode', 'append_work')\n"
        "rec = {\n"
        "    'cwd': str(cwd),\n"
        "    'argv': sys.argv[1:],\n"
        "    'claude_config_dir': os.environ.get('CLAUDE_CONFIG_DIR'),\n"
        "    'prompt': prompt,\n"
        "    'mode': mode,\n"
        "    'tray_private_env': os.environ.get('AGENTNAVE_TRAY_PRIVATE_CLIENT'),\n"
        "}\n"
        f"with open({str(trace_file)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(rec, ensure_ascii=False) + '\\n')\n"
        "if mode == 'slow_ok':\n"
        "    started = mode_doc.get('started_file')\n"
        "    if started:\n"
        "        Path(started).write_text('started', encoding='utf-8')\n"
        "    gate = mode_doc.get('gate_file')\n"
        "    deadline = time.monotonic() + 10.0\n"
        "    while gate and not Path(gate).exists() and time.monotonic() < deadline:\n"
        "        time.sleep(0.02)\n"
        "    p = cwd / 'work.md'\n"
        "    p.write_text(p.read_text(encoding='utf-8') + '- [observed] 慢速完成 [2026-12-14]\\n', encoding='utf-8')\n"
        "elif mode == 'concurrent_user_edit':\n"
        "    real_file = Path(mode_doc['real_file'])\n"
        "    real_file.write_text(real_file.read_text(encoding='utf-8') + '- [stated] 并发新增 [2026-12-14]\\n', encoding='utf-8')\n"
        "    p = cwd / 'work.md'\n"
        "    p.write_text(p.read_text(encoding='utf-8') + '- [observed] 模型改动 [2026-12-14]\\n', encoding='utf-8')\n"
        "elif mode == 'delete_stated':\n"
        "    p = cwd / 'preferences.md'\n"
        "    p.write_text('---\\ndescription: 偏好\\n---\\n- [observed] 被模型替换 [2026-12-14]\\n', encoding='utf-8')\n"
        "elif mode == 'create_top_level':\n"
        "    (cwd / 'invented.md').write_text('- [observed] 非法新页 [2026-12-14]\\n', encoding='utf-8')\n"
        "elif mode == 'fail':\n"
        "    print(json.dumps({'type': 'result', 'result': '模拟失败', 'session_id': 'sess-fail', 'num_turns': 1, 'is_error': True}))\n"
        "    sys.exit(1)\n"
        "elif mode == 'specialist_json':\n"
        "    reply_json = json.dumps(mode_doc['payload'], ensure_ascii=False)\n"
        "    print(json.dumps({'type': 'result', 'result': f'```json\\n{reply_json}\\n```', 'session_id': 'sess-sdream', 'num_turns': 1, 'is_error': False}))\n"
        "    sys.exit(0)\n"
        "elif mode == 'specialist_sleep':\n"
        "    time.sleep(5.0)\n"
        "elif mode == 'append_work':\n"
        "    p = cwd / 'work.md'\n"
        "    p.write_text(p.read_text(encoding='utf-8') + '- [observed] 假数据项目进展 [2026-12-14]\\n', encoding='utf-8')\n"
        "print(json.dumps({'type': 'result', 'result': '已完成整理。', 'session_id': 'sess-dream', 'num_turns': 1, 'is_error': False}))\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if os.name == "nt":
        wrapper = tmp_path / "claude.cmd"
        wrapper.write_text(f'@"{sys.executable}" "%~dp0claude.py" %*\r\n', encoding="utf-8")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(AdapterHooks, "is_installed", _always_installed)
    return trace_file, mode_file


def _setup_dream_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, Path, Path]:
    """Configure isolated data root, memory root, local seat, and fake CLI."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir()
    (mem_dir / "profile.md").write_text(
        "---\ndescription: 身份\n---\n- [stated] 假身份条目 [2026-11-28]\n",
        encoding="utf-8",
    )
    (mem_dir / "preferences.md").write_text(
        "---\ndescription: 偏好\n---\n- [stated] 必须保留的原话偏好 [2026-11-28]\n",
        encoding="utf-8",
    )
    (mem_dir / "work.md").write_text(
        "---\ndescription: 工作\n---\n- [observed] 初始工作事实 [2026-12-01]\n",
        encoding="utf-8",
    )
    (data_dir / "settings.json").write_text(
        json.dumps(
            {"version": 1, "max_running": 4, "memory": {"root": str(mem_dir)}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (data_dir / "decision-seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "decision_provider": "gemini",
                "decision_model": "gemini-decision-1",
                "seats": [
                    {
                        "id": "dream-seat",
                        "role": "Dream Seat",
                        "kind": "custom",
                        "difficulty": "medium",
                        "access": "write",
                        "provider": "claude",
                        "model": "claude-sonnet-4-5",
                        "effort": "medium",
                        "description": "Local seat for dreaming tests",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    monkeypatch.delenv("AGENTNAVE_PREVIEW", raising=False)
    trace_file, mode_file = _install_fake_dream_cli(tmp_path, monkeypatch)
    return data_dir, mem_dir, trace_file, mode_file


def _make_session_file(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / "sessions" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_dream_skill_is_packaged_and_readable() -> None:
    skill = load_dream_skill()
    assert "agentnave-dream" in skill
    assert "通用记忆" in skill

    pyproject = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    force_include = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force_include.get("skills/agentnave-dream") == "agentnave/skills/agentnave-dream"


def test_adapt_general_sources_distinguishes_same_day_new_turns(tmp_path: Path) -> None:
    session_file = _make_session_file(tmp_path, "s1.jsonl", '{"role":"user","text":"turn1"}\n')
    raw1: list[dict[str, object]] = [
        {
            "id": "claude:abc",
            "path": str(session_file),
            "provider": "claude",
            "provenance": "user",
            "time": "2026-12-14T09:00:00+08:00",
            "session_id": "abc",
            "cwd": "/fake/project",
        }
    ]
    first = adapt_general_sources(raw1)
    assert len(first) == 1
    assert first[0]["id"] == adapt_general_sources(raw1)[0]["id"]
    assert "session_id" in str(first[0]["locator"])

    # Adding a new turn on the same day changes the file size and/or timestamp -> new source id.
    session_file.write_text(
        '{"role":"user","text":"turn1"}\n{"role":"user","text":"turn2"}\n',
        encoding="utf-8",
    )
    raw2: list[dict[str, object]] = [{**raw1[0], "time": "2026-12-14T15:30:00+08:00"}]
    second = adapt_general_sources(raw2)
    assert second[0]["id"] != first[0]["id"]


@pytest.mark.asyncio
async def test_dream_plan_and_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_dream_env(tmp_path, monkeypatch)
    seen_calls: list[dict[str, object]] = []

    def _capture_sources(
        _root: Path,
        _day: object,
        *,
        lookback_days: int = 0,
        min_idle_seconds: int = 0,
    ) -> list[dict[str, object]]:
        seen_calls.append({"lookback_days": lookback_days, "min_idle_seconds": min_idle_seconds})
        return []

    monkeypatch.setattr(dream_mod, "dream_sources", _capture_sources)

    async with Client(mcp) as client:
        # Empty sources -> empty plan (no general item scheduled, zero model calls).
        res = await client.call_tool("bot_memory_action", {"action": "dream_plan", "day": DAY})
        assert not res.is_error
        assert _payload(res.structured_content) == {"items": []}
        assert seen_calls[-1] == {"lookback_days": 0, "min_idle_seconds": 0}

        # With idle_minutes and lookback_days forwarded and one unprocessed source -> general item planned.
        src_file = tmp_path / "plan-src.jsonl"
        src_file.write_text("hello\n", encoding="utf-8")
        _patch_sources(
            monkeypatch,
            [
                {
                    "id": "claude:plan-1",
                    "path": str(src_file),
                    "provider": "claude",
                    "provenance": "user",
                    "time": f"{DAY}T09:00:00+08:00",
                }
            ],
        )
        res_with_src = await client.call_tool(
            "bot_memory_action",
            {"action": "dream_plan", "day": DAY, "idle_minutes": 30, "lookback_days": 1},
        )
        assert not res_with_src.is_error
        assert _payload(res_with_src.structured_content) == {
            "items": [{"bot": None, "scope": "general"}]
        }

        bad_day = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": "2026-02-30"}
        )
        assert bad_day.is_error

        bad_lookback = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": DAY, "lookback_days": 2}
        )
        assert bad_lookback.is_error

        monkeypatch.setenv("AGENTNAVE_PREVIEW", "1")
        preview_res = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": DAY}
        )
        assert preview_res.is_error
        monkeypatch.delenv("AGENTNAVE_PREVIEW", raising=False)

        monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", raising=False)
        non_private = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": DAY}
        )
        assert non_private.is_error


@pytest.mark.asyncio
async def test_dream_run_happy_path_duplicate_and_new_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, mem_dir, trace_file, _mode_file = _setup_dream_env(tmp_path, monkeypatch)
    session_file = _make_session_file(tmp_path, "chat.jsonl", '{"role":"user","text":"机密原文"}\n')
    current_sources: list[dict[str, object]] = [
        {
            "id": "claude:sess-1",
            "path": str(session_file),
            "provider": "claude",
            "provenance": "user",
            "time": "2026-12-14T10:00:00+08:00",
            "session_id": "sess-1",
        },
        {
            "id": "codex:sess-unknown",
            "path": str(session_file),
            "provider": "codex",
            "provenance": "unknown",
            "time": "2026-12-14T10:05:00+08:00",
        },
    ]
    _patch_sources(monkeypatch, current_sources)

    async with Client(mcp) as client:
        res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not res.is_error
        payload = _payload(res.structured_content)
        assert payload["status"] == "completed"

        # Real memory root got the validated edit, while CLI only saw the isolated temp copy.
        assert "假数据项目进展" in (mem_dir / "work.md").read_text(encoding="utf-8")
        traces = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
        assert len(traces) == 1
        assert Path(traces[0]["cwd"]) != mem_dir
        assert not Path(traces[0]["cwd"]).exists()  # cleaned up, zero residue
        assert str(mem_dir) not in traces[0]["prompt"]
        assert "本轮工作副本目录" in traces[0]["prompt"]
        assert "定时任务提示词" in traces[0]["prompt"]
        assert "provenance=unknown" in traces[0]["prompt"]
        assert traces[0]["tray_private_env"] is None

        # Journal exists under <data_root>/dreams/ and leaks no text.
        jpath = journal_path(data_dir, DAY)
        journal = jpath.read_text(encoding="utf-8")
        assert "work.md +1/-0" in journal
        assert "假数据项目进展" not in journal
        assert "机密原文" not in journal

        # Invocation is recorded and restart_safe is True after settlement.
        inv = await client.call_tool("list_invocations", {})
        inv_payload = _payload(inv.structured_content)
        assert inv_payload["restart_safe"] is True
        assert inv_payload.get("blockers", []) == []

        # Repeating the same day after assistant/tool output grows the JSONL file (same last user
        # message timestamp) must NOT change revision or invoke the model again.
        session_file.write_text(
            '{"role":"user","text":"机密原文"}\n'
            '{"role":"assistant","text":"长回复与工具日志，文件变大但没有新用户消息"}\n',
            encoding="utf-8",
        )
        dup = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not dup.is_error
        assert _payload(dup.structured_content)["status"] == "skipped"
        assert len(trace_file.read_text(encoding="utf-8").splitlines()) == 1

        # New turn in the same session on the same day triggers a new run instead of skipping.
        session_file.write_text(
            '{"role":"user","text":"机密原文"}\n{"role":"user","text":"下午新轮次"}\n',
            encoding="utf-8",
        )
        current_sources[0] = {**current_sources[0], "time": "2026-12-14T16:00:00+08:00"}
        again = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not again.is_error
        assert _payload(again.structured_content)["status"] == "completed"
        assert len(trace_file.read_text(encoding="utf-8").splitlines()) == 2


@pytest.mark.asyncio
async def test_dream_run_no_sources_skips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir, _mem_dir, trace_file, _mode_file = _setup_dream_env(tmp_path, monkeypatch)
    _patch_sources(monkeypatch, [])

    async with Client(mcp) as client:
        res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not res.is_error
        assert _payload(res.structured_content)["status"] == "skipped"
        assert not trace_file.exists()
        assert not (data_dir / "dreams").exists()


@pytest.mark.asyncio
async def test_dream_run_blocks_stated_deletion_before_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, mem_dir, _trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    session_file = _make_session_file(tmp_path, "s.jsonl", '{"role":"user","text":"hi"}\n')
    _patch_sources(
        monkeypatch,
        [
            {
                "id": "claude:s1",
                "path": str(session_file),
                "provider": "claude",
                "provenance": "user",
                "time": "2026-12-14T10:00:00+08:00",
            }
        ],
    )
    original_prefs = (mem_dir / "preferences.md").read_text(encoding="utf-8")
    mode_file.write_text(json.dumps({"mode": "delete_stated"}), encoding="utf-8")

    async with Client(mcp) as client:
        res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not res.is_error
        assert _payload(res.structured_content)["status"] == "conflict"
        # Critical: the deleted [stated] line MUST remain intact on disk.
        assert (mem_dir / "preferences.md").read_text(encoding="utf-8") == original_prefs
        journal = journal_path(data_dir, DAY).read_text(encoding="utf-8")
        assert "冲突：[stated] 行不见了：preferences.md" in journal
        assert "必须保留的原话偏好" not in journal

        # Because conflict is not marked completed, a retry with valid edits succeeds.
        mode_file.write_text(json.dumps({"mode": "append_work"}), encoding="utf-8")
        retry = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not retry.is_error
        assert _payload(retry.structured_content)["status"] == "completed"


@pytest.mark.asyncio
async def test_dream_run_preserves_concurrent_user_edit_and_rejects_new_top_level_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _data_dir, mem_dir, _trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    session_file = _make_session_file(tmp_path, "s.jsonl", '{"role":"user","text":"hi"}\n')
    _patch_sources(
        monkeypatch,
        [
            {
                "id": "claude:s1",
                "path": str(session_file),
                "provider": "claude",
                "provenance": "user",
                "time": "2026-12-14T10:00:00+08:00",
            }
        ],
    )
    mode_file.write_text(
        json.dumps({"mode": "concurrent_user_edit", "real_file": str(mem_dir / "work.md")}),
        encoding="utf-8",
    )

    async with Client(mcp) as client:
        res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not res.is_error
        assert _payload(res.structured_content)["status"] == "conflict"
        work_text = (mem_dir / "work.md").read_text(encoding="utf-8")
        assert "并发新增" in work_text
        assert "模型改动" not in work_text

        # Illegal new top-level page is also rejected before landing.
        mode_file.write_text(json.dumps({"mode": "create_top_level"}), encoding="utf-8")
        res2 = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not res2.is_error
        assert _payload(res2.structured_content)["status"] == "conflict"
        assert not (mem_dir / "invented.md").exists()


@pytest.mark.asyncio
async def test_dream_run_failure_concurrency_restart_safe_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, mem_dir, _trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    session_file = _make_session_file(tmp_path, "s.jsonl", '{"role":"user","text":"hi"}\n')
    _patch_sources(
        monkeypatch,
        [
            {
                "id": "claude:s1",
                "path": str(session_file),
                "provider": "claude",
                "provenance": "user",
                "time": "2026-12-14T10:00:00+08:00",
            }
        ],
    )

    async with Client(mcp) as client:
        # 1. Model failure records failed and does not touch memory root.
        mode_file.write_text(json.dumps({"mode": "fail"}), encoding="utf-8")
        failed = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not failed.is_error
        assert _payload(failed.structured_content)["status"] == "failed"
        assert not journal_path(data_dir, DAY).exists()

        # 2. In-flight run blocks restart_safe and turns a concurrent call into conflict.
        started_file = tmp_path / "started.flag"
        gate_file = tmp_path / "gate.flag"
        mode_file.write_text(
            json.dumps(
                {
                    "mode": "slow_ok",
                    "started_file": str(started_file),
                    "gate_file": str(gate_file),
                }
            ),
            encoding="utf-8",
        )
        task1 = asyncio.create_task(
            client.call_tool(
                "bot_memory_action",
                {
                    "action": "dream_run",
                    "day": DAY,
                    "bot": None,
                    "scope": "general",
                    "seat": "dream-seat",
                    "prefilter": False,
                    "manager_session_id": "tray-dream",
                },
            )
        )
        for _ in range(100):
            if started_file.exists():
                break
            await asyncio.sleep(0.02)
        assert started_file.exists()

        inv_busy = _payload((await client.call_tool("list_invocations", {})).structured_content)
        assert inv_busy["restart_safe"] is False
        assert any(b["kind"] == "dream_run" for b in inv_busy["blockers"])

        overlap = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not overlap.is_error
        assert _payload(overlap.structured_content)["status"] == "conflict"

        # 3. Cancelling an in-flight dream_run cleans up and restores restart_safe.
        task1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task1
        inv_after: dict[str, Any] = {}
        for _ in range(50):
            inv_after = _payload(
                (await client.call_tool("list_invocations", {})).structured_content
            )
            if inv_after.get("restart_safe") is True:
                break
            await asyncio.sleep(0.05)
        assert inv_after.get("restart_safe") is True
        assert "慢速完成" not in (mem_dir / "work.md").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_dream_run_prefilter_update_guard_and_scope_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, _mem_dir, trace_file, _mode_file = _setup_dream_env(tmp_path, monkeypatch)
    chatter = _make_session_file(tmp_path, "chatter.jsonl", "纯寒暄测试")
    useful = _make_session_file(tmp_path, "useful.jsonl", "用户明确表达偏好")
    errored = _make_session_file(tmp_path, "errored.jsonl", "触发打分错误")
    _patch_sources(
        monkeypatch,
        [
            {
                "id": "claude:drop",
                "path": str(chatter),
                "provider": "claude",
                "provenance": "user",
                "time": "2026-12-14T09:00:00+08:00",
            },
            {
                "id": "claude:keep",
                "path": str(useful),
                "provider": "claude",
                "provenance": "user",
                "time": "2026-12-14T10:00:00+08:00",
            },
            {
                "id": "claude:err",
                "path": str(errored),
                "provider": "claude",
                "provenance": "user",
                "time": "2026-12-14T11:00:00+08:00",
            },
        ],
    )
    seen_excerpts: list[str] = []

    def fake_scorer(excerpt: str) -> Answers:
        seen_excerpts.append(excerpt)
        if "纯寒暄" in excerpt:
            return {"worth": YesNoAnswer(probability=0.05)}
        if "打分错误" in excerpt:
            return {"worth": DecisionError("network", "offline")}
        return {"worth": YesNoAnswer(probability=0.95)}

    monkeypatch.setattr(dream_mod, "_build_prefilter_scorer", lambda: fake_scorer)

    async with Client(mcp) as client:
        res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": True,
                "manager_session_id": "tray-dream",
            },
        )
        assert not res.is_error
        assert _payload(res.structured_content)["status"] == "completed"
        assert len(seen_excerpts) == 3
        traces = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
        assert "claude:drop" not in traces[0]["prompt"]
        assert "claude:keep" in traces[0]["prompt"]
        assert "claude:err" in traces[0]["prompt"]

        # Rejects steward, blank bot, unknown specialist bot, bad general scope, and update drain.
        for bad_args in [
            {"bot": "steward", "scope": "p-123"},
            {"bot": "   ", "scope": "p-123"},
            {"bot": "unknown-bot", "scope": "p-123"},
            {"bot": None, "scope": "not-general"},
        ]:
            bad = await client.call_tool(
                "bot_memory_action",
                {
                    "action": "dream_run",
                    "day": DAY,
                    "seat": "dream-seat",
                    "prefilter": False,
                    "manager_session_id": "tray-dream",
                    **bad_args,
                },
            )
            assert bad.is_error

        now_ms = time.time_ns() // 1_000_000
        (data_dir / GUARD_FILENAME).write_text(
            json.dumps(
                {
                    "version": GUARD_VERSION,
                    "state": "draining",
                    "target_version": "1.20.0",
                    "app_version": "1.19.1",
                    "pid": os.getpid(),
                    "started_ms": now_ms,
                    "updated_ms": now_ms,
                }
            ),
            encoding="utf-8",
        )
        drained = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert drained.is_error


def _setup_v3_specialist(tmp_path: Path, data_dir: Path) -> tuple[BotConfig, str, list[str]]:
    bots_root = tmp_path / "bots-root"
    (bots_root / "analyst").mkdir(parents=True)
    (bots_root / "steward").mkdir(parents=True)
    (data_dir / "bots.json").write_text(
        json.dumps(
            {
                "version": 3,
                "root": str(bots_root),
                "bots": [
                    {"id": "analyst", "name": "Analyst", "description": "Code analyst"},
                    {"id": "steward", "name": "Steward", "description": "Retired steward"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    doc = read_bots(data_dir)
    assert doc is not None
    bot = next(entry for entry in doc.bots if entry.id == "analyst")
    proj1 = tmp_path / "repo-alpha"
    proj1.mkdir(parents=True)
    subprocess.run(["git", "init", str(proj1)], check=True, capture_output=True)
    scope1 = bot_projects.resolve_project(proj1)
    assert scope1 is not None
    bot_projects.apply_project_observations(
        bot,
        scope1,
        [
            MemoryProposal(
                tier="log", action="write", text="先核对契约夹具再改双端实现，可显著降低漂移"
            )
        ],
        source="task:t-1",
        data_root=data_dir,
    )
    bot_projects.apply_project_observations(
        bot,
        scope1,
        [
            MemoryProposal(
                tier="log",
                action="write",
                text="改动公共协议前先跑契约回归测试，能提前暴露字段缺漏",
            )
        ],
        source="task:t-2",
        data_root=data_dir,
    )
    obs = bot_projects.read_project_observations(bot, scope1.key)
    return bot, scope1.key, [item["fact_id"] for item in obs]


@pytest.mark.asyncio
async def test_specialist_dream_plan_run_retract_and_non_leaking_diary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, _mem_dir, trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    bot, scope_key, fact_ids = _setup_v3_specialist(tmp_path, data_dir)
    _patch_sources(monkeypatch, [])

    async with Client(mcp) as client:
        plan = _payload(
            (
                await client.call_tool("bot_memory_action", {"action": "dream_plan", "day": DAY})
            ).structured_content
        )
        assert plan == {
            "items": [
                {"bot": "analyst", "scope": scope_key},
            ]
        }

        prepared = prepare_specialist_dream(bot, scope_key, day=DAY, data_root=data_dir)
        assert prepared is not None
        snap = prepared.snapshot
        mode_file.write_text(
            json.dumps(
                {
                    "mode": "specialist_json",
                    "payload": {
                        "bot": "analyst",
                        "scope": scope_key,
                        "expected_methods_sha": snap.methods_sha,
                        "expected_logs_sha": snap.project_logs_sha,
                        "proposals": [
                            {
                                "action": "promote",
                                "text": "修改跨端协议前先核对黄金夹具并执行契约回归测试",
                                "sources": [
                                    f"{scope_key}/{fact_ids[0]}",
                                    f"{scope_key}/{fact_ids[1]}",
                                ],
                                "evidence": "test:contract-regression",
                                "applicability": "涉及跨进程或跨语言共享协议的任何仓库",
                            }
                        ],
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        run_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": "analyst",
                "scope": scope_key,
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not run_res.is_error
        assert _payload(run_res.structured_content)["status"] == "completed"

        # Isolated read-only temp cwd was cleaned up.
        traces = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
        assert len(traces) == 1
        assert not Path(traces[0]["cwd"]).exists()

        # Method landed, history recorded, and shared diary leaks no private text.
        _sha, methods = bot_projects.read_methods(bot)
        assert len(methods) == 1
        method_id = methods[0]["method_id"]
        diary = (data_dir / "dreams" / f"{DAY}.md").read_text(encoding="utf-8")
        assert f"[specialist:analyst] [scope:{scope_key}]" in diary
        assert "黄金夹具" not in diary
        assert "降低漂移" not in diary

        # Re-running with no new observations skips without calling the CLI.
        skip_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": "analyst",
                "scope": scope_key,
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not skip_res.is_error
        assert _payload(skip_res.structured_content)["status"] == "skipped"
        assert len(trace_file.read_text(encoding="utf-8").splitlines()) == 1

        # Retract the promoted method on a subsequent verified observation.
        proj1 = tmp_path / "repo-alpha"
        scope1 = bot_projects.resolve_project(proj1)
        assert scope1 is not None
        bot_projects.apply_project_observations(
            bot,
            scope1,
            [
                MemoryProposal(
                    tier="log",
                    action="write",
                    text="该规则已由自动校验替代，无需重复手工步骤",
                )
            ],
            source="task:t-3",
            data_root=data_dir,
        )
        obs_after = bot_projects.read_project_observations(bot, scope_key)
        third_id = obs_after[-1]["fact_id"]
        prep2 = prepare_specialist_dream(bot, scope_key, day=DAY, data_root=data_dir)
        assert prep2 is not None
        mode_file.write_text(
            json.dumps(
                {
                    "mode": "specialist_json",
                    "payload": {
                        "bot": "analyst",
                        "scope": scope_key,
                        "expected_methods_sha": prep2.snapshot.methods_sha,
                        "expected_logs_sha": prep2.snapshot.project_logs_sha,
                        "proposals": [
                            {
                                "action": "retract",
                                "method_id": method_id,
                                "sources": [f"{scope_key}/{third_id}"],
                                "evidence": "review:superseded-by-ci",
                                "reason": "outdated",
                            }
                        ],
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        retract_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": "analyst",
                "scope": scope_key,
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not retract_res.is_error
        assert _payload(retract_res.structured_content)["status"] == "completed"
        assert bot_projects.read_methods(bot)[1] == []


@pytest.mark.asyncio
async def test_specialist_dream_stale_snapshot_reconcile_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, _mem_dir, trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    bot, scope_key, fact_ids = _setup_v3_specialist(tmp_path, data_dir)

    async with Client(mcp) as client:
        # 1. Stale snapshot (wrong methods_sha) is rejected cleanly.
        mode_file.write_text(
            json.dumps(
                {
                    "mode": "specialist_json",
                    "payload": {
                        "bot": "analyst",
                        "scope": scope_key,
                        "expected_methods_sha": "0" * 64,
                        "expected_logs_sha": "0" * 64,
                        "proposals": [],
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        stale_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": "analyst",
                "scope": scope_key,
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not stale_res.is_error
        assert _payload(stale_res.structured_content)["status"] == "failed"

        # 2. Timeout protection cancels the child invocation and restores restart_safe.
        monkeypatch.setattr(dream_mod, "DREAM_ITEM_TIMEOUT_SECONDS", 0.25)
        mode_file.write_text(json.dumps({"mode": "specialist_sleep"}), encoding="utf-8")
        timeout_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": "analyst",
                "scope": scope_key,
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not timeout_res.is_error
        assert _payload(timeout_res.structured_content)["status"] == "failed"
        inv = _payload((await client.call_tool("list_invocations", {})).structured_content)
        assert inv["restart_safe"] is True
        monkeypatch.setattr(dream_mod, "DREAM_ITEM_TIMEOUT_SECONDS", 7200.0)

        # 3. Interrupted partial commit is reconciled on dream_run without spawning the CLI.
        prep = prepare_specialist_dream(bot, scope_key, day=DAY, data_root=data_dir)
        assert prep is not None

        def _crash_after_write(stage: str) -> None:
            if stage == "after_methods_write":
                raise RuntimeError("simulated crash after methods.md write")

        with pytest.raises(RuntimeError, match="simulated crash"):
            finish_specialist_dream(
                bot,
                prep,
                {
                    "bot": "analyst",
                    "scope": scope_key,
                    "expected_methods_sha": prep.snapshot.methods_sha,
                    "expected_logs_sha": prep.snapshot.project_logs_sha,
                    "proposals": [
                        {
                            "action": "promote",
                            "text": "跨端改动前先验证黄金夹具并跑回归测试",
                            "sources": [
                                f"{scope_key}/{fact_ids[0]}",
                                f"{scope_key}/{fact_ids[1]}",
                            ],
                            "evidence": "test:recovery-check",
                            "applicability": "通用跨端仓库",
                        }
                    ],
                },
                data_root=data_dir,
                _fault_hook=_crash_after_write,
            )
        calls_before = len(trace_file.read_text(encoding="utf-8").splitlines())
        rec_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": "analyst",
                "scope": scope_key,
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not rec_res.is_error
        rec_payload = _payload(rec_res.structured_content)
        assert rec_payload["status"] == "completed"
        assert "recovered_partial_commit" in rec_payload["summary"]
        assert len(trace_file.read_text(encoding="utf-8").splitlines()) == calls_before
        diary = (data_dir / "dreams" / f"{DAY}.md").read_text(encoding="utf-8")
        assert "recovered=1" in diary


@pytest.mark.asyncio
async def test_dream_run_rejects_readonly_seat_upfront_and_releases_lock_on_settle_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, _mem_dir, _trace_file, _mode_file = _setup_dream_env(tmp_path, monkeypatch)
    # Add a read-only custom seat alongside the writable dream-seat.
    seats_path = data_dir / "decision-seats.json"
    seats_doc = json.loads(seats_path.read_text(encoding="utf-8"))
    seats_doc["seats"].append(
        {
            "id": "ro-seat",
            "role": "Read-only Seat",
            "kind": "custom",
            "difficulty": "easy",
            "access": "read",
            "provider": "claude",
            "model": "claude-sonnet-4-5",
            "effort": "low",
            "description": "Read-only seat",
        }
    )
    seats_path.write_text(json.dumps(seats_doc, ensure_ascii=False), encoding="utf-8")
    _patch_sources(monkeypatch, [])

    async with Client(mcp) as client:
        # Even with no sources, read-only seat & seat='auto' are rejected upfront for general dream.
        ro_general = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "ro-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert ro_general.is_error

        auto_general = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "auto",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert auto_general.is_error

        # Settlement exception must not leak the general dream day lock.
        session_file = _make_session_file(tmp_path, "s.jsonl", '{"role":"user","text":"hi"}\n')
        _patch_sources(
            monkeypatch,
            [
                {
                    "id": "claude:s-lock",
                    "path": str(session_file),
                    "provider": "claude",
                    "provenance": "user",
                    "time": "2026-12-14T10:00:00+08:00",
                }
            ],
        )

        async def _boom(*_args: object, **_kwargs: object) -> dict[str, str]:
            raise RuntimeError("boom during settle")

        orig_settle = dream_mod._settle_general_work_copy  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(dream_mod, "_settle_general_work_copy", _boom)
        err_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert err_res.is_error

        monkeypatch.setattr(dream_mod, "_settle_general_work_copy", orig_settle)
        ok_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not ok_res.is_error
        assert _payload(ok_res.structured_content)["status"] == "completed"


@pytest.mark.asyncio
async def test_dream_run_direct_selection_without_seats_and_fake_cli_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, mem_dir, trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    # Remove all seat files: direct dreaming must work with zero configured seats.
    (data_dir / "decision-seats.json").unlink()
    work_account_dir = tmp_path / "claude-work-home"
    work_account_dir.mkdir()
    (data_dir / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "Work Claude",
                        "dir": str(work_account_dir),
                        "managed": True,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (data_dir / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {
                        "models": {
                            "claude-sonnet-4-5": {"efforts": ["low", "medium", "high"]},
                            "claude-haiku-4-5": {"efforts": []},
                        },
                        "allowed_models": ["claude-sonnet-4-5", "claude-haiku-4-5"],
                    }
                },
                "modes": {
                    "task": {"claude": {"models": ["claude-sonnet-4-5", "claude-haiku-4-5"]}},
                    "discussion": {},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (data_dir / "permissions.json").write_text(
        json.dumps({"version": 1, "clis": {"claude": "auto"}}, ensure_ascii=False),
        encoding="utf-8",
    )
    session_file = _make_session_file(
        tmp_path, "direct.jsonl", '{"role":"user","text":"直选偏好"}\n'
    )
    _patch_sources(
        monkeypatch,
        [
            {
                "id": "claude:direct-1",
                "path": str(session_file),
                "provider": "claude",
                "provenance": "user",
                "time": "2026-12-14T10:00:00+08:00",
            }
        ],
    )
    bot, scope_key, fact_ids = _setup_v3_specialist(tmp_path, data_dir)

    async with Client(mcp) as client:
        # 1. General dream with direct provider + named account + model + effort (no seat).
        gen_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "provider": "claude",
                "account": "work",
                "model": "claude-sonnet-4-5",
                "effort": "high",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not gen_res.is_error
        assert _payload(gen_res.structured_content)["status"] == "completed"
        assert "假数据项目进展" in (mem_dir / "work.md").read_text(encoding="utf-8")

        traces = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
        assert len(traces) == 1
        argv = traces[0]["argv"]
        assert "--model" in argv and argv[argv.index("--model") + 1] == "claude-sonnet-4-5"
        assert "--effort" in argv and argv[argv.index("--effort") + 1] == "high"
        assert "--permission-mode" in argv and argv[argv.index("--permission-mode") + 1] == "auto"
        assert traces[0]["claude_config_dir"] == str(work_account_dir.resolve())

        # 2. Specialist dream with direct provider + default account (None) + native default effort (None).
        prepared = prepare_specialist_dream(bot, scope_key, day=DAY, data_root=data_dir)
        assert prepared is not None
        snap = prepared.snapshot
        mode_file.write_text(
            json.dumps(
                {
                    "mode": "specialist_json",
                    "payload": {
                        "bot": "analyst",
                        "scope": scope_key,
                        "expected_methods_sha": snap.methods_sha,
                        "expected_logs_sha": snap.project_logs_sha,
                        "proposals": [
                            {
                                "action": "promote",
                                "text": "直选模型无工位也能稳定提炼员工经验并遵守只读建议协议",
                                "sources": [
                                    f"{scope_key}/{fact_ids[0]}",
                                    f"{scope_key}/{fact_ids[1]}",
                                ],
                                "evidence": "test:direct-specialist",
                                "applicability": "无工位配置下的所有仓库",
                            }
                        ],
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        spec_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": "analyst",
                "scope": scope_key,
                "provider": "claude",
                "account": None,
                "model": "claude-sonnet-4-5",
                "effort": None,
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert not spec_res.is_error
        assert _payload(spec_res.structured_content)["status"] == "completed"
        traces = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
        assert len(traces) == 2
        argv2 = traces[1]["argv"]
        assert "--model" in argv2 and argv2[argv2.index("--model") + 1] == "claude-sonnet-4-5"
        assert "--effort" not in argv2
        assert traces[1]["claude_config_dir"] is None
        assert len(bot_projects.read_methods(bot)[1]) == 1


@pytest.mark.asyncio
async def test_dream_run_direct_and_legacy_validation_no_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, _mem_dir, trace_file, _mode_file = _setup_dream_env(tmp_path, monkeypatch)
    (data_dir / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {
                        "models": {
                            "claude-sonnet-4-5": {"efforts": ["low", "medium", "high"]},
                        },
                        "allowed_models": ["claude-sonnet-4-5"],
                    },
                    "antigravity": {
                        "models": {"gemini-3-pro": {"efforts": ["low", "medium"]}},
                        "allowed_models": ["gemini-3-pro"],
                    },
                    "grok": {
                        "models": {"grok-4": {"efforts": []}},
                        "allowed_models": ["grok-4"],
                    },
                    "codex": {
                        "models": {"gpt-5.4": {"efforts": ["medium", "high"]}},
                        "allowed_models": ["gpt-5.4"],
                    },
                },
                "modes": {
                    "task": {
                        "claude": {"models": ["claude-sonnet-4-5"]},
                        "antigravity": {"models": ["gemini-3-pro"]},
                        "grok": {"models": ["grok-4"]},
                    },
                    "discussion": {},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # Give legacy dream-seat a fallback and random_candidates=True to prove no fallback/randomization.
    seats_path = data_dir / "decision-seats.json"
    seats_doc = json.loads(seats_path.read_text(encoding="utf-8"))
    seats_doc["random_candidates"] = True
    seats_doc["seats"][0]["fallbacks"] = [{"provider": "grok", "model": "grok-4", "effort": ""}]
    seats_path.write_text(json.dumps(seats_doc, ensure_ascii=False), encoding="utf-8")
    _patch_sources(monkeypatch, [])

    async with Client(mcp) as client:
        # bot_memory_action stays hidden from public list_tools.
        public_names = {tool.name for tool in (await client.list_tools()).tools}
        assert "bot_memory_action" not in public_names

        invalid_cases: list[dict[str, Any]] = [
            {},  # no target at all
            {"seat": "dream-seat", "provider": "claude"},  # mixed seat + provider
            {"seat": "dream-seat", "model": "claude-sonnet-4-5"},  # mixed seat + model
            {"seat": "dream-seat", "account": "work"},  # mixed seat + account
            {"seat": "dream-seat", "effort": "low"},  # mixed seat + effort
            {"provider": "claude"},  # missing model
            {"model": "claude-sonnet-4-5"},  # missing provider
            {"provider": "claude", "model": "*"},  # wildcard model
            {"provider": "devin", "model": "devin-1"},  # retired provider
            {"provider": "bogus", "model": "m1"},  # unknown provider
            {"provider": "codex", "model": "gpt-5.4"},  # disabled in members.json
            {"provider": "claude", "model": "claude-opus-4-6"},  # disallowed model
            {"provider": "claude", "model": "claude-sonnet-4-5", "effort": "max"},  # bad effort
            {"provider": "antigravity", "model": "gemini-3-pro", "effort": "high"},  # unsupported
            {"provider": "claude", "account": "ghost", "model": "claude-sonnet-4-5"},  # missing acc
            {"provider": "claude", "account": "default", "model": "claude-sonnet-4-5"},  # reserved
            {"provider": "grok", "account": "work", "model": "grok-4"},  # no account support
        ]
        for extra in invalid_cases:
            res = await client.call_tool(
                "bot_memory_action",
                {
                    "action": "dream_run",
                    "day": DAY,
                    "bot": None,
                    "scope": "general",
                    "prefilter": False,
                    "manager_session_id": "tray-dream",
                    **extra,
                },
            )
            assert res.is_error, f"Expected error for {extra!r}"

        # Cooling-down primary target is rejected for both direct and legacy seat (no fallback!).
        until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        (data_dir / "provider-health.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "providers": {
                        "claude": {
                            "models": {"claude-sonnet-4-5": {"code": "quota", "until": until}}
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        direct_cool = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "provider": "claude",
                "model": "claude-sonnet-4-5",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert direct_cool.is_error

        legacy_cool = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "seat": "dream-seat",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert legacy_cool.is_error
        (data_dir / "provider-health.json").unlink()

        # Uninstalled CLI is rejected upfront.
        monkeypatch.setattr(AdapterHooks, "is_installed", _never_installed)
        uninstalled = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "provider": "claude",
                "model": "claude-sonnet-4-5",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert uninstalled.is_error
        monkeypatch.setattr(AdapterHooks, "is_installed", _always_installed)

        # Preview and non-private channel guards still apply to valid direct selection.
        monkeypatch.setenv("AGENTNAVE_PREVIEW", "1")
        prev = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "provider": "claude",
                "model": "claude-sonnet-4-5",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert prev.is_error
        monkeypatch.delenv("AGENTNAVE_PREVIEW", raising=False)

        monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", raising=False)
        non_priv = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "bot": None,
                "scope": "general",
                "provider": "claude",
                "model": "claude-sonnet-4-5",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert non_priv.is_error
        assert not trace_file.exists()
