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
import time
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.client import Client

from agentnave import dream as dream_mod
from agentnave.adapters.base import AdapterHooks
from agentnave.decision_model import Answers, DecisionError, YesNoAnswer
from agentnave.dream import adapt_general_sources, load_dream_skill
from agentnave.general_dream import journal_path
from agentnave.mcp_server import mcp
from agentnave.update_guard import GUARD_FILENAME, GUARD_VERSION

DAY = "2026-12-14"


def _payload(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value)


def _always_installed(_self: object) -> bool:
    return True


def _patch_sources(monkeypatch: pytest.MonkeyPatch, sources: list[dict[str, object]]) -> None:
    def _fake_sources(_root: Path, _day: object) -> list[dict[str, object]]:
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
        "elif mode == 'append_work':\n"
        "    p = cwd / 'work.md'\n"
        "    p.write_text(p.read_text(encoding='utf-8') + '- [observed] 假数据项目进展 [2026-12-14]\\n', encoding='utf-8')\n"
        "print(json.dumps({'type': 'result', 'result': '已完成整理。', 'session_id': 'sess-dream', 'num_turns': 1, 'is_error': False}))\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if os.name == "nt":
        wrapper = tmp_path / "claude.cmd"
        wrapper.write_text(f'@"{os.sys.executable}" "%~dp0claude.py" %*\r\n', encoding="utf-8")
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

    async with Client(mcp) as client:
        res = await client.call_tool("bot_memory_action", {"action": "dream_plan", "day": DAY})
        assert not res.is_error
        assert _payload(res.structured_content) == {"items": [{"bot": None, "scope": "general"}]}

        bad_day = await client.call_tool(
            "bot_memory_action", {"action": "dream_plan", "day": "2026-02-30"}
        )
        assert bad_day.is_error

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

        # Repeating the same day with identical sources is skipped without calling the CLI again.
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

        # Rejects steward, blank bot, unmerged specialist bot, bad general scope, and update drain.
        for bad_args in [
            {"bot": "steward", "scope": "p-123"},
            {"bot": "   ", "scope": "p-123"},
            {"bot": "analyst", "scope": "p-123"},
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
