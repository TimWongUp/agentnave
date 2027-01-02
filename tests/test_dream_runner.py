"""End-to-end tests for general dreaming and the shared dream execution channel (ADR-0152,
ADR-0153, ADR-0154).

Runs through the real hidden MCP tool `bot_memory_action` with a fake CLI executable and
isolated data/memory roots under `tmp_path`. General dreaming is read-only: the fake CLI only
prints a JSON proposal, and the service validates and lands it. Never touches real user data,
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
from mcp_startup import client_after_startup

from agentnave import bot_projects
from agentnave import dream as dream_mod
from agentnave.adapters.base import AdapterHooks
from agentnave.bots import BotConfig, read_bots
from agentnave.dream import load_dream_skill
from agentnave.general_dream import journal_path, read_state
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


def _general_reply(text: str = "假数据项目进展", page: str = "work.md") -> dict[str, object]:
    return {
        "digests": [{"source": "S1", "summary": "用户聊了项目进展"}],
        "ops": [
            {
                "action": "add",
                "kind": "fact",
                "page": page,
                "new_text": text,
                "stated": False,
                "refs": ["S1#1"],
                "reason": "会话里提到",
            }
        ],
    }


def _install_fake_dream_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Install a fake claude CLI that prints a reply chosen by a control file (never edits)."""
    trace_file = tmp_path / "dream-cli-trace.jsonl"
    mode_file = tmp_path / "dream-cli-mode.json"
    mode_file.write_text(json.dumps({"mode": "append_work"}), encoding="utf-8")
    default_reply = json.dumps(_general_reply(), ensure_ascii=False)

    script = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "prompt = sys.stdin.buffer.read().decode('utf-8')\n"
        "cwd = Path.cwd()\n"
        f"mode_doc = json.loads(Path({str(mode_file)!r}).read_text(encoding='utf-8'))\n"
        "mode = mode_doc.get('mode', 'append_work')\n"
        f"reply = {default_reply!r}\n"
        "rec = {\n"
        "    'cwd': str(cwd),\n"
        "    'cwd_entries': sorted(p.name for p in cwd.iterdir()),\n"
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
        "    reply = reply.replace('假数据项目进展', '慢速完成')\n"
        "elif mode == 'concurrent_user_edit':\n"
        "    real_file = Path(mode_doc['real_file'])\n"
        "    real_file.write_text(real_file.read_text(encoding='utf-8') + '- 用户并发手写 [2026-12-14]\\n', encoding='utf-8')\n"
        "    reply = reply.replace('假数据项目进展', '模型改动')\n"
        "elif mode == 'json':\n"
        "    reply = json.dumps(mode_doc['payload'], ensure_ascii=False)\n"
        "elif mode == 'fail':\n"
        "    print(json.dumps({'type': 'result', 'result': '模拟失败', 'session_id': 'sess-fail', 'num_turns': 1, 'is_error': True}))\n"
        "    sys.exit(1)\n"
        "elif mode == 'specialist_json':\n"
        "    reply_json = json.dumps(mode_doc['payload'], ensure_ascii=False)\n"
        "    print(json.dumps({'type': 'result', 'result': f'```json\\n{reply_json}\\n```', 'session_id': 'sess-sdream', 'num_turns': 1, 'is_error': False}))\n"
        "    sys.exit(0)\n"
        "elif mode == 'specialist_sleep':\n"
        "    time.sleep(5.0)\n"
        "print(json.dumps({'type': 'result', 'result': reply, 'session_id': 'sess-dream', 'num_turns': 1, 'is_error': False}))\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if os.name == "nt":
        wrapper = tmp_path / "claude.cmd"
        wrapper.write_text(f'@"{sys.executable}" -X utf8 "%~dp0claude.py" %*\r\n', encoding="utf-8")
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
    (data_dir / "decision-model.json").write_text(
        '{"version":1,"decision_provider":"gemini","decision_model":"gemini-decision-1"}'
    )
    (data_dir / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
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


def _make_session_file(
    tmp_path: Path, name: str, *texts: str, start: str = "2026-12-14T02:00:00Z"
) -> Path:
    """A Claude-format session with one user turn per text, one second apart."""
    path = tmp_path / "sessions" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    _append_turns(path, *texts, start=start)
    return path


def _append_turns(path: Path, *texts: str, start: str) -> None:
    base = time.mktime(time.strptime(start, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    with path.open("a", encoding="utf-8") as handle:
        for offset, text in enumerate(texts):
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(base + offset))
            event = {
                "type": "user",
                "timestamp": stamp,
                "message": {"role": "user", "content": text},
            }
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def _claude_source(path: Path, sid: str, provenance: str = "user") -> dict[str, object]:
    return {
        "id": f"claude:{sid}",
        "path": str(path),
        "provider": "claude",
        "provenance": provenance,
        "time": "2026-12-14T10:00:00+08:00",
        "session_id": sid,
    }


def _general_args(**extra: object) -> dict[str, object]:
    return {
        "action": "dream_run",
        "day": DAY,
        "bot": None,
        "scope": "general",
        "seat": "dream-seat",
        "prefilter": False,
        "manager_session_id": "tray-dream",
        **extra,
    }


def _traces(trace_file: Path) -> list[dict[str, Any]]:
    if not trace_file.exists():
        return []
    return [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]


def test_dream_skill_is_packaged_and_readable() -> None:
    skill = load_dream_skill()
    assert "agn-dream" in skill
    assert "通用记忆" in skill
    assert "path=" not in skill

    pyproject = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    force_include = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force_include.get("skills/agn-dream") == "agentnave/skills/agn-dream"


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

        # A session with a real new user turn -> general item planned.
        src_file = _make_session_file(tmp_path, "plan-src.jsonl", "hello")
        _patch_sources(monkeypatch, [_claude_source(src_file, "plan-1")])
        res_with_src = await client.call_tool(
            "bot_memory_action",
            {"action": "dream_plan", "day": DAY, "idle_minutes": 120, "lookback_days": 7},
        )
        assert not res_with_src.is_error
        assert _payload(res_with_src.structured_content) == {
            "items": [{"bot": None, "scope": "general"}]
        }

        # Batch threshold: 1 session is below min_sessions=3, while 3 ready sessions pass.
        res_below_batch = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_plan",
                "day": DAY,
                "idle_minutes": 120,
                "lookback_days": 7,
                "min_sessions": 3,
            },
        )
        assert not res_below_batch.is_error
        assert _payload(res_below_batch.structured_content) == {"items": []}

        src_2 = _make_session_file(tmp_path, "plan-src-2.jsonl", "second")
        src_3 = _make_session_file(tmp_path, "plan-src-3.jsonl", "third")
        _patch_sources(
            monkeypatch,
            [
                _claude_source(src_file, "plan-1"),
                _claude_source(src_2, "plan-2"),
                _claude_source(src_3, "plan-3"),
            ],
        )
        res_met_batch = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_plan",
                "day": DAY,
                "idle_minutes": 120,
                "lookback_days": 7,
                "min_sessions": 3,
            },
        )
        assert not res_met_batch.is_error
        assert _payload(res_met_batch.structured_content) == {
            "items": [{"bot": None, "scope": "general"}]
        }

        # A session whose file has no readable message is not real work.
        noise = tmp_path / "sessions" / "noise.jsonl"
        noise.write_text("not json\n", encoding="utf-8")
        _patch_sources(monkeypatch, [_claude_source(noise, "noise")])
        res_noise = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": DAY}
        )
        assert _payload(res_noise.structured_content) == {"items": []}

        bad_day = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": "2026-02-30"}
        )
        assert bad_day.is_error
        english = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": "2026-02-30", "lang": "en"}
        )
        assert english.is_error and "day must be a valid local date" in str(english.content)

        bad_lookback = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": DAY, "lookback_days": 8}
        )
        assert bad_lookback.is_error

        bad_min_sessions = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": DAY, "min_sessions": 51}
        )
        assert bad_min_sessions.is_error

        bad_since = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": DAY, "since": "not-a-time"}
        )
        assert bad_since.is_error

        # Exact `since` timestamp prevents scanning same-day sessions older than enable time.
        old_before_since = tmp_path / "sessions" / "before-since.jsonl"
        old_before_since.write_text(
            json.dumps(
                {
                    "type": "user",
                    "uuid": "old-u1",
                    "timestamp": "2026-12-14T09:00:00+08:00",
                    "message": {"role": "user", "content": "启用前消息"},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        after_since = tmp_path / "sessions" / "after-since.jsonl"
        after_since.write_text(
            json.dumps(
                {
                    "type": "user",
                    "uuid": "new-u1",
                    "timestamp": "2026-12-14T12:00:00+08:00",
                    "message": {"role": "user", "content": "启用后消息"},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        _patch_sources(monkeypatch, [_claude_source(old_before_since, "old-before")])
        res_before = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_plan",
                "day": "2026-12-15",
                "lookback_days": 1,
                "min_sessions": 1,
                "since": "2026-12-14T11:00:00+08:00",
            },
        )
        assert not res_before.is_error
        assert _payload(res_before.structured_content) == {"items": []}

        _patch_sources(monkeypatch, [_claude_source(after_since, "after-enable")])
        res_after = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_plan",
                "day": "2026-12-15",
                "lookback_days": 1,
                "min_sessions": 1,
                "since": "2026-12-14T11:00:00+08:00",
            },
        )
        assert not res_after.is_error
        assert _payload(res_after.structured_content) == {
            "items": [{"bot": None, "scope": "general"}]
        }

        # Already-watermarked session receiving a message while auto-organize was off (09:00)
        # must still be excluded once re-enabled at 11:00; later messages (>=11:00) must omit
        # pre-enable turns from CONTEXT as well.
        wm_session = tmp_path / "sessions" / "watermarked-since.jsonl"
        wm_ev1 = {
            "type": "user",
            "uuid": "wm-u1",
            "timestamp": "2026-12-14T08:00:00+08:00",
            "message": {"role": "user", "content": "初始消息"},
        }
        wm_session.write_text(json.dumps(wm_ev1) + "\n", encoding="utf-8")
        from datetime import datetime as _dt

        from agentnave import dream_sources as _ds

        wm_src = _claude_source(wm_session, "wm-since")
        first_delta = _ds.extract_session_delta(
            wm_src, None, _dt.fromisoformat("2026-12-14T00:00:00+08:00")
        )
        assert first_delta.end is not None
        state_path = tmp_path / "data" / "dreams" / "general-state.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps(
                {
                    "version": 2,
                    "sessions": {
                        "claude:wm-since": {
                            "last_time": first_delta.last_time,
                            "last_hash": first_delta.last_hash,
                            "last_index": first_delta.last_index,
                            "last_activity": first_delta.last_activity,
                            "provider": "claude",
                            "path": str(wm_session),
                            "missed": 0,
                            "missing_since": None,
                        }
                    },
                    "pending_ops": [],
                    "migrated_at": None,
                }
            ),
            encoding="utf-8",
        )
        wm_ev2 = {
            "type": "user",
            "uuid": "wm-u2",
            "timestamp": "2026-12-14T09:00:00+08:00",
            "message": {"role": "user", "content": "DISABLED9"},
        }
        with wm_session.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(wm_ev2) + "\n")
        _patch_sources(monkeypatch, [wm_src])
        res_wm_before = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_plan",
                "day": "2026-12-15",
                "lookback_days": 1,
                "min_sessions": 1,
                "since": "2026-12-14T11:00:00+08:00",
            },
        )
        assert not res_wm_before.is_error
        assert _payload(res_wm_before.structured_content) == {"items": []}

        # Append a message after `since` (12:00): it enters the delta, while 08:00/09:00 stay out of CONTEXT.
        wm_ev3 = {
            "type": "user",
            "uuid": "wm-u3",
            "timestamp": "2026-12-14T12:00:00+08:00",
            "message": {"role": "user", "content": "AFTER12"},
        }
        with wm_session.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(wm_ev3) + "\n")
        since_dt = _dt.fromisoformat("2026-12-14T11:00:00+08:00")
        after_delta = _ds.extract_session_delta(
            wm_src, first_delta.end, since_dt, min_time=since_dt
        )
        assert after_delta.status == "ok"
        assert [t.text for t in after_delta.turns] == ["AFTER12"]
        assert after_delta.context == ()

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
async def test_dream_run_read_only_happy_path_zero_increment_and_new_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, mem_dir, trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    reply = _general_reply()
    reply["digests"] = [
        {"source": "S1", "summary": "用户聊了项目进展"},
        {"source": "S2", "summary": "来源不明的任务，没有可记的"},
    ]
    mode_file.write_text(json.dumps({"mode": "json", "payload": reply}), encoding="utf-8")
    session_file = _make_session_file(tmp_path, "chat.jsonl", "机密原文：项目推进到第一期")
    unknown_file = _make_session_file(tmp_path, "other.jsonl", "脚本发来的任务")
    current_sources: list[dict[str, object]] = [
        _claude_source(session_file, "sess-1"),
        _claude_source(unknown_file, "sess-unknown", "unknown"),
    ]
    _patch_sources(monkeypatch, current_sources)

    async with client_after_startup() as client:
        res = await client.call_tool("bot_memory_action", _general_args())
        assert not res.is_error
        payload = _payload(res.structured_content)
        assert payload["status"] == "completed"
        assert payload["summary"].startswith(f"通用记忆 {DAY}：2 个来源，work.md +1/-0")

        # The service landed the validated proposal in natural style; the CLI only read text.
        work = (mem_dir / "work.md").read_text(encoding="utf-8")
        assert "- 假数据项目进展 [2026-12-14]\n" in work
        traces = _traces(trace_file)
        assert len(traces) == 1
        prompt = traces[0]["prompt"]
        assert traces[0]["cwd_entries"] == []
        assert not Path(traces[0]["cwd"]).exists()  # cleaned up, zero residue
        assert str(mem_dir) not in prompt
        assert str(session_file) not in prompt and "path=" not in prompt
        assert "[S1#1 USER" in prompt and "来源 unknown" in prompt
        assert "work.md:L4  - [observed] 初始工作事实 [2026-12-01]" in prompt
        assert traces[0]["tray_private_env"] is None

        # Journal and run record live under <data_root>/dreams/ and leak no session text.
        journal = journal_path(data_dir, DAY).read_text(encoding="utf-8")
        assert "work.md +1/-0" in journal
        assert "假数据项目进展" not in journal and "机密原文" not in journal
        runs = list((data_dir / "dreams" / "runs").glob("*.json"))
        assert len(runs) == 1
        assert str(session_file) not in runs[0].read_text(encoding="utf-8")
        manifests = list((data_dir / "dreams" / "landed-manifests").glob("*.json"))
        assert len(manifests) == 1

        inv_payload = _payload((await client.call_tool("list_invocations", {})).structured_content)
        assert inv_payload["restart_safe"] is True
        assert inv_payload.get("blockers", []) == []

        # Assistant output appended after the watermark is not a new delta: zero model calls.
        with session_file.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "type": "assistant",
                        "timestamp": "2026-12-14T02:10:00Z",
                        "message": {"role": "assistant", "content": "长回复，没有新用户消息"},
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        dup = await client.call_tool("bot_memory_action", _general_args())
        assert _payload(dup.structured_content)["status"] == "skipped"
        assert len(_traces(trace_file)) == 1

        # A new user turn feeds only that turn (plus one prior exchange as context).
        _append_turns(session_file, "下午新轮次", start="2026-12-14T06:00:00Z")
        again = await client.call_tool("bot_memory_action", _general_args())
        assert _payload(again.structured_content)["status"] == "completed"
        traces = _traces(trace_file)
        assert len(traces) == 2
        second = traces[1]["prompt"]
        block = second[second.rfind("<sessions>") :]
        # The unconsumed assistant tail and the new user turn; the old turn is context only.
        assert "[S1#1 AGENT" in block and "[S1#2 USER" in block and "下午新轮次" in block
        assert "[CONTEXT USER]\n机密原文" in block and "[S1#3" not in block
        assert "脚本发来的任务" not in second


@pytest.mark.asyncio
async def test_dream_run_no_sources_skips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir, _mem_dir, trace_file, _mode_file = _setup_dream_env(tmp_path, monkeypatch)
    _patch_sources(monkeypatch, [])

    async with Client(mcp) as client:
        res = await client.call_tool("bot_memory_action", _general_args())
        assert not res.is_error
        assert _payload(res.structured_content)["status"] == "skipped"
        assert not trace_file.exists()
        assert not (data_dir / "dreams").exists()


@pytest.mark.asyncio
async def test_dream_run_repo_lessons_follows_the_tray_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _data_dir, _mem_dir, trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    repo = tmp_path / "flag-repo"
    repo.mkdir()
    for args in (
        ["init", "-b", "main"],
        [
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            "commit",
            "--allow-empty",
            "-m",
            "i",
        ],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    lessons = repo / "docs" / "lessons.md"
    lesson = {
        "action": "add",
        "kind": "lesson",
        "project": "R1",
        "refs": ["S1#1"],
        "sources": ["#9"],
        "new_text": "现象：构建命中旧缓存；原因：未清 dist；避免方法：构建前清理",
        "reason": "踩到并解决",
    }
    mode_file.write_text(
        json.dumps({"mode": "json", "payload": {"digests": [], "ops": [lesson]}}),
        encoding="utf-8",
    )
    session_file = _make_session_file(tmp_path, "repo.jsonl", "构建命中旧缓存，PR #9 修好了")
    _patch_sources(monkeypatch, [{**_claude_source(session_file, "sess-r"), "cwd": str(repo)}])

    async with Client(mcp) as client:
        off = await client.call_tool("bot_memory_action", _general_args())
        assert not off.is_error
        prompt = _traces(trace_file)[0]["prompt"]
        assert "<repo_projects>" not in prompt and "lesson" not in prompt
        assert not lessons.exists()

        _append_turns(session_file, "又踩了一次，PR #9", start="2026-12-14T06:00:00Z")
        on = await client.call_tool("bot_memory_action", _general_args(repo_lessons=True))
        assert not on.is_error
        prompt = _traces(trace_file)[1]["prompt"]
        assert "<repo_projects>" in prompt and "kind=lesson" in prompt
        assert "构建前清理（出处：PR #9）" in lessons.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_dream_run_never_auto_writes_stated_resident_or_new_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, mem_dir, _trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    session_file = _make_session_file(tmp_path, "s.jsonl", "我其实更喜欢长回复")
    _patch_sources(monkeypatch, [_claude_source(session_file, "s1")])
    before = {p.name: p.read_text(encoding="utf-8") for p in mem_dir.glob("*.md")}
    mode_file.write_text(
        json.dumps(
            {
                "mode": "json",
                "payload": {
                    "digests": [{"source": "S1", "summary": "用户改口"}],
                    "ops": [
                        {
                            "action": "retire",
                            "page": "preferences.md",
                            "line": 4,
                            "old_text": "- [stated] 必须保留的原话偏好 [2026-11-28]",
                            "stated": True,
                            "refs": ["S1#1"],
                            "reason": "用户改口",
                        },
                        {
                            "action": "add",
                            "kind": "fact",
                            "page": "invented.md",
                            "new_text": "非法新页",
                            "stated": False,
                            "refs": ["S1#1"],
                            "reason": "新页",
                        },
                    ],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    async with Client(mcp) as client:
        res = await client.call_tool("bot_memory_action", _general_args())
        payload = _payload(res.structured_content)
        assert payload["status"] == "completed"
        assert "未采用 2 条（待采纳 1 条）" in payload["summary"]
        assert {p.name: p.read_text(encoding="utf-8") for p in mem_dir.glob("*.md")} == before
        assert not (mem_dir / "invented.md").exists()
        record = json.loads(
            next((data_dir / "dreams" / "runs").glob("*.json")).read_text(encoding="utf-8")
        )
        assert [u["adoptable"] for u in record["unapplied"]] == [True, False]


@pytest.mark.asyncio
async def test_dream_run_concurrent_edit_keeps_pending_ops_and_lands_without_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, mem_dir, trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    session_file = _make_session_file(tmp_path, "s.jsonl", "项目有进展")
    _patch_sources(monkeypatch, [_claude_source(session_file, "s1")])
    mode_file.write_text(
        json.dumps({"mode": "concurrent_user_edit", "real_file": str(mem_dir / "work.md")}),
        encoding="utf-8",
    )

    async with Client(mcp) as client:
        res = await client.call_tool("bot_memory_action", _general_args())
        assert _payload(res.structured_content)["status"] == "conflict"
        work_text = (mem_dir / "work.md").read_text(encoding="utf-8")
        assert "用户并发手写" in work_text and "模型改动" not in work_text
        assert len(read_state(data_dir)["pending_ops"]) == 1

        plan = await client.call_tool("bot_memory_action", {"action": "dream_plan", "day": DAY})
        assert _payload(plan.structured_content) == {"items": [{"bot": None, "scope": "general"}]}

        retry = await client.call_tool("bot_memory_action", _general_args())
        assert _payload(retry.structured_content)["status"] == "completed"
        work_text = (mem_dir / "work.md").read_text(encoding="utf-8")
        assert "- 用户并发手写 [2026-12-14]\n" in work_text
        assert "- 模型改动 [2026-12-14]\n" in work_text
        assert len(_traces(trace_file)) == 1  # the pending proposal landed without the model


@pytest.mark.asyncio
async def test_dream_run_failure_concurrency_restart_safe_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, mem_dir, _trace_file, mode_file = _setup_dream_env(tmp_path, monkeypatch)
    session_file = _make_session_file(tmp_path, "s.jsonl", "hi")
    _patch_sources(monkeypatch, [_claude_source(session_file, "s1")])

    async with Client(mcp) as client:
        # 1. Model failure records failed, moves no watermark and does not touch memory root.
        mode_file.write_text(json.dumps({"mode": "fail"}), encoding="utf-8")
        failed = await client.call_tool("bot_memory_action", _general_args())
        assert not failed.is_error
        assert _payload(failed.structured_content)["status"] == "failed"
        assert not journal_path(data_dir, DAY).exists()
        assert read_state(data_dir)["sessions"] == {}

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
        task1 = asyncio.create_task(client.call_tool("bot_memory_action", _general_args()))
        for _ in range(100):
            if started_file.exists():
                break
            await asyncio.sleep(0.02)
        assert started_file.exists()

        inv_busy = _payload((await client.call_tool("list_invocations", {})).structured_content)
        assert inv_busy["restart_safe"] is False
        assert any(b["kind"] == "dream_run" for b in inv_busy["blockers"])

        overlap = await client.call_tool("bot_memory_action", _general_args())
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
        assert read_state(data_dir)["sessions"] == {}


@pytest.mark.asyncio
async def test_dream_run_retired_prefilter_update_guard_and_scope_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, _mem_dir, trace_file, _mode_file = _setup_dream_env(tmp_path, monkeypatch)
    chatter = _make_session_file(tmp_path, "chatter.jsonl", "纯寒暄测试")
    useful = _make_session_file(tmp_path, "useful.jsonl", "用户明确表达偏好")
    _patch_sources(
        monkeypatch,
        [_claude_source(chatter, "drop"), _claude_source(useful, "keep")],
    )
    assert not hasattr(dream_mod, "_build_prefilter_scorer")

    async with Client(mcp) as client:
        # prefilter=True is still accepted but no longer filters anything or calls a scorer.
        res = await client.call_tool("bot_memory_action", _general_args(prefilter=True))
        assert not res.is_error
        assert _payload(res.structured_content)["status"] == "completed"
        traces = _traces(trace_file)
        assert len(traces) == 1
        assert "纯寒暄测试" in traces[0]["prompt"] and "用户明确表达偏好" in traces[0]["prompt"]

        # Rejects steward, blank bot, unknown specialist bot, bad general scope, and update drain.
        for bad_args in [
            {"bot": "steward", "scope": "p-123"},
            {"bot": "   ", "scope": "p-123"},
            {"bot": "unknown-bot", "scope": "p-123"},
            {"bot": None, "scope": "not-general"},
        ]:
            bad = await client.call_tool("bot_memory_action", _general_args(**bad_args))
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
        drained = await client.call_tool("bot_memory_action", _general_args())
        assert drained.is_error
        assert "running a memory dream is paused" in str(drained.content)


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
@pytest.mark.parametrize("memory", [False, True])
@pytest.mark.parametrize("specialists", [False, True])
async def test_general_and_specialist_dreams_follow_their_own_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memory: bool, specialists: bool
) -> None:
    data_dir, _mem_dir, trace_file, _mode_file = _setup_dream_env(tmp_path, monkeypatch)
    _bot, scope_key, _facts = _setup_v3_specialist(tmp_path, data_dir)
    path = data_dir / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings["extensions"] = {"memory_dream": memory, "specialists": specialists}
    path.write_text(json.dumps(settings), encoding="utf-8")
    source = _claude_source(_make_session_file(tmp_path, "s.jsonl", "hello"), "s-1")
    if memory:
        _patch_sources(monkeypatch, [source])
    else:

        def unused(*_args: object, **_kwargs: object) -> None:
            pytest.fail("sessions are scanned for general memory only")

        monkeypatch.setattr(dream_mod, "dream_sources", unused)
    from agentnave.dream_ledger import write_run_record

    general = {"bot": None, "scope": "general"}
    specialist = {"bot": "analyst", "scope": scope_key}
    async with Client(mcp) as client:

        async def call(**arguments: object) -> Any:
            return await client.call_tool("bot_memory_action", arguments)

        plan = _payload((await call(action="dream_plan", day=DAY)).structured_content)
        assert plan["items"] == [general] * memory + [specialist] * specialists
        run = {**_general_args(), "seat": "missing"}
        for on, item in ((memory, general), (specialists, specialist)):
            result = await client.call_tool("bot_memory_action", {**run, **item})
            assert result.is_error and ("扩展未开启" in str(result.content)) is not on
            run_id = f"20261214T120000Z-{'a' if item is general else 'b'}bcd1234"
            write_run_record(data_dir, {"run_id": run_id, "day": DAY, "unapplied": [], **item})
            actions = ["dream_undo"]
            if item is general:
                actions += ["dream_adopt", "dream_dismiss"]
            for action in actions:
                index = {} if action == "dream_undo" else {"proposal_index": 0}
                result = await call(action=action, run_id=run_id, **index)
                assert ("扩展未开启" in str(result.content)) is not on
    assert _traces(trace_file) == []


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
                                "reason": "在跨端协议改动中多次防止字段漂移，适合跨仓库复用",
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
        method_text = methods[0]["text"]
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
                                "target": "M01",
                                "old_text": method_text,
                                "sources": [f"{scope_key}/{third_id}"],
                                "reason": "该规则已由自动校验替代，无需保留手工步骤",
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

    async with client_after_startup() as client:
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
                            "reason": "跨端仓库变更中可稳定防回归",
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
    seats_path = data_dir / "seats.json"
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
        # General dreaming is read-only now: a read-only seat is fine, seat='auto' is still rejected.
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
        assert not ro_general.is_error
        assert _payload(ro_general.structured_content)["status"] == "skipped"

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
        missing = await client.call_tool(
            "bot_memory_action",
            {
                "action": "dream_run",
                "day": DAY,
                "scope": "general",
                "seat": "gone",
                "prefilter": False,
                "manager_session_id": "tray-dream",
            },
        )
        assert (
            missing.is_error
            and "gone" in str(missing.content)
            and "does not exist" in str(missing.content)
        )

        # Settlement exception must not leak the general dream day lock.
        session_file = _make_session_file(tmp_path, "s.jsonl", "hi")
        _patch_sources(monkeypatch, [_claude_source(session_file, "s-lock")])

        async def _boom(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("boom during settle")

        orig_run = dream_mod._run_batches  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(dream_mod, "_run_batches", _boom)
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

        monkeypatch.setattr(dream_mod, "_run_batches", orig_run)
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
    (data_dir / "seats.json").unlink()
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
    session_file = _make_session_file(tmp_path, "direct.jsonl", "直选偏好")
    _patch_sources(monkeypatch, [_claude_source(session_file, "direct-1")])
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
                                "reason": "无工位直选模型路径的通用经验提炼方法",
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
    seats_path = data_dir / "seats.json"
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


@pytest.mark.asyncio
async def test_bot_memory_action_dream_adopt_and_dream_undo_e2e_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hidden `bot_memory_action` supports tray-private `dream_adopt` and `dream_undo` and enforces
    private channel, preview, and update_guard gates."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir()
    (mem_dir / "profile.md").write_text("# Profile\n", encoding="utf-8")
    (mem_dir / "work.md").write_text("---\ndescription: 工作\n---\n", encoding="utf-8")
    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "memory": {"root": str(mem_dir), "apps": {}}}),
        encoding="utf-8",
    )

    # Seed a general dream run record with one applied op and one adoptable resident proposal.
    from agentnave.dream_ledger import text_sha, write_run_record

    before_work = (mem_dir / "work.md").read_text(encoding="utf-8")
    added_work_line = "- 负责新项目 [2026-12-14]"
    after_work = before_work + added_work_line + "\n"
    (mem_dir / "work.md").write_text(after_work, encoding="utf-8")
    run_id = "20261214T120000Z-abcd1234"
    write_run_record(
        data_dir,
        {
            "run_id": run_id,
            "scope": "general",
            "bot": None,
            "day": DAY,
            "at": "2026-12-14T12:00:00Z",
            "status": "completed",
            "summary": "work.md +1/-0",
            "sources": [],
            "digests": [{"source": "S1", "summary": "讨论了新项目"}],
            "applied": [
                {
                    "page": "work.md",
                    "action": "add",
                    "old_text": None,
                    "new_text": added_work_line,
                    "prev_line": None,
                    "reason": "项目进展",
                    "refs": ["S1#1"],
                    "stated": False,
                }
            ],
            "unapplied": [
                {
                    "page": "profile.md",
                    "action": "add",
                    "old_text": None,
                    "new_text": "- 喜欢简洁输出 [2026-12-14]",
                    "reason": "表达习惯",
                    "refs": ["S1#1"],
                    "stated": False,
                    "adoptable": True,
                    "reject_reason": "常驻页不自动写入，待用户采纳",
                }
            ],
            "files": [
                {"file": "work.md", "before": text_sha(before_work), "after": text_sha(after_work)}
            ],
            "undone": False,
        },
    )

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    monkeypatch.delenv("AGENTNAVE_PREVIEW", raising=False)

    async with Client(mcp) as client:
        # 1. Non-tray-private caller is refused for both actions.
        monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", raising=False)
        for args in (
            {"action": "dream_adopt", "run_id": run_id, "proposal_index": 0},
            {"action": "dream_undo", "run_id": run_id},
        ):
            res = await client.call_tool("bot_memory_action", args)
            assert res.is_error

        monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")

        # 2. Preview build is refused.
        monkeypatch.setenv("AGENTNAVE_PREVIEW", "1")
        for args in (
            {"action": "dream_adopt", "run_id": run_id, "proposal_index": 0},
            {"action": "dream_undo", "run_id": run_id},
        ):
            res = await client.call_tool("bot_memory_action", args)
            assert res.is_error
        monkeypatch.delenv("AGENTNAVE_PREVIEW", raising=False)

        # 3. Update guard keeps protocol errors in English for all dream actions.
        now_ms = time.time_ns() // 1_000_000
        guard_path = data_dir / GUARD_FILENAME
        guard_path.write_text(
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
        for lang in (None, "zh", "en"):
            for action, label in (
                ("dream_adopt", "adopting a resident-page proposal"),
                ("dream_dismiss", "dismissing a resident-page proposal"),
                ("dream_undo", "undoing a memory dream"),
            ):
                request: dict[str, object] = {"action": action, "run_id": run_id}
                if action != "dream_undo":
                    request["proposal_index"] = 0
                if lang is not None:
                    request["lang"] = lang
                res = await client.call_tool("bot_memory_action", request)
                assert res.is_error
                assert f"{label} is paused" in str(res.content)
        guard_path.unlink()

        # 4. dream_adopt succeeds and writes profile.md.
        adopted = await client.call_tool(
            "bot_memory_action",
            {"action": "dream_adopt", "run_id": run_id, "proposal_index": 0},
        )
        assert not adopted.is_error
        assert _payload(adopted.structured_content)["status"] == "completed"
        assert "- 喜欢简洁输出 [2026-12-14]" in (mem_dir / "profile.md").read_text(encoding="utf-8")

        # 5. dream_undo succeeds and restores work.md.
        undone = await client.call_tool(
            "bot_memory_action",
            {"action": "dream_undo", "run_id": run_id},
        )
        assert not undone.is_error
        assert _payload(undone.structured_content)["status"] == "completed"
        assert (mem_dir / "work.md").read_text(encoding="utf-8") == before_work


@pytest.mark.asyncio
async def test_run_shielded_thread_waits_for_worker_on_cancellation() -> None:
    """V4: cancelling a coroutine awaiting a shielded thread must not unwind (and release
    caller locks) until the in-flight worker thread finishes."""
    import threading

    import agentnave.dream as dream_mod

    run_shielded = dream_mod._run_shielded_thread  # pyright: ignore[reportPrivateUsage]
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow_writer() -> str:
        entered.set()
        release.wait(timeout=5.0)
        finished.set()
        return "done"

    task = asyncio.create_task(run_shielded(slow_writer))
    while not entered.is_set():
        await asyncio.sleep(0.01)

    task.cancel()
    await asyncio.sleep(0.05)
    # Second cancellation must STILL not unwind while worker is running (R2-4).
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()
    assert not finished.is_set()

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()
