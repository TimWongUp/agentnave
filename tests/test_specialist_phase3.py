"""Phase 3 specialist discovery, skills, non-T3 & T3 execution tests (ADR-0153)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.client import Client

from agentnave import bots as bots_mod
from agentnave import decision_engine, mcp_runtime, t3
from agentnave.adapters import codex as codex_adapter
from agentnave.adapters.base import AdapterHooks
from agentnave.bots import (
    MAX_SKILLS,
    BotConfig,
    BotsFile,
    BotSkillRef,
    build_bot_context,
    resolve_bot_identifier,
    verify_bot_skills,
)
from agentnave.core import SUBAGENT_INSTRUCTIONS, TASK_SEPARATOR
from agentnave.decision_model import (
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
    Score,
    ScoreAnswer,
)
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.seat_recommendation import NO_SPECIALIST_MATCH_KEY
from agentnave.t3_cache import InstanceAvailability, InstanceModels
from agentnave.t3_recommend import T3RecommendTask, recommend_t3_seats
from agentnave.t3_seats import T3SeatsFile


def _payload(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value)


def _install_fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install a fake claude executable that records prompts, config dirs, and optional delay."""
    trace_file = tmp_path / "phase3_traces.jsonl"
    claude = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    claude.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        "prompt = sys.stdin.buffer.read().decode('utf-8')\n"
        f"assert prompt.startswith({SUBAGENT_INSTRUCTIONS!r})\n"
        f"head, task = prompt.split({TASK_SEPARATOR!r}, 1)\n"
        "if 'SLEEP:' in task:\n"
        "    delay = float(task.split('SLEEP:', 1)[1].strip().split()[0])\n"
        "    time.sleep(delay)\n"
        "rec = {\n"
        "    'provider': 'claude',\n"
        "    'config_dir': os.environ.get('CLAUDE_CONFIG_DIR'),\n"
        "    'cwd': os.getcwd(),\n"
        "    'head': head,\n"
        "    'task': task,\n"
        "    'argv': sys.argv[1:],\n"
        "}\n"
        f"with open({str(trace_file)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(rec, ensure_ascii=False) + '\\n')\n"
        "reply = '## Summary\\n记忆：测试技能经验\\nOK'\n"
        "sess = 'sess-phase3-claude'\n"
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
    monkeypatch.setattr(codex_adapter, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex_adapter, "_WINDOWS_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    def _installed(_self: object) -> bool:
        return True

    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)
    return trace_file


def _patch_decision_client(monkeypatch: pytest.MonkeyPatch, client: _FakeDecisionClient) -> None:
    def _factory(_cfg: object) -> _FakeDecisionClient:
        return client

    monkeypatch.setattr(decision_engine, "client_for_config", _factory)


def _read_traces(trace_file: Path) -> list[dict[str, Any]]:
    if not trace_file.is_file():
        return []
    return [
        json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines() if line
    ]


class _FakeDecisionClient:
    """Deterministic fake decision client that captures requests and returns scripted answers."""

    def __init__(
        self,
        chooser: Callable[[str, Choice], ChoiceAnswer | DecisionError],
        *,
        fail_all: DecisionError | None = None,
        on_score_only: Callable[[], None] | None = None,
    ) -> None:
        self._chooser = chooser
        self._fail_all = fail_all
        self._on_score_only = on_score_only
        self.requests: list[DecisionRequest] = []

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> dict[str, Any]:
        del timeout
        self.requests.append(request)
        if self._fail_all is not None:
            raise self._fail_all
        if self._on_score_only and list(request.questions) == ["difficulty"]:
            self._on_score_only()
        result: dict[str, Any] = {}
        for key, question in request.questions.items():
            if isinstance(question, Score):
                result[key] = ScoreAnswer(0)
                continue
            assert isinstance(question, Choice)
            result[key] = self._chooser(key, question)
        return result


def _setup_data_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    host: Host,
    bots: list[dict[str, Any]],
    seats: list[dict[str, Any]] | None = None,
    orchestration_preset: str = "decision",
    accounts: list[dict[str, Any]] | None = None,
) -> tuple[Path, Path]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", host)
    t3.reset_t3_mode_cache()

    clean_dir = tmp_path / "clean-claude"
    clean_dir.mkdir(parents=True, exist_ok=True)
    acc_list = (
        accounts
        if accounts is not None
        else [
            {
                "id": "claude-clean",
                "provider": "claude",
                "label": "Clean Claude",
                "dir": str(clean_dir),
                "managed": True,
                "kind": "clean",
                "shares": None,
            }
        ]
    )
    (data_dir / "accounts.json").write_text(
        json.dumps({"version": 1, "accounts": acc_list}), encoding="utf-8"
    )
    from agentnave import bots as bots_module

    bots_doc = {"version": 3, "root": str(bots_module.default_bots_root()), "bots": bots}
    (data_dir / "bots.json").write_text(json.dumps(bots_doc, ensure_ascii=False), encoding="utf-8")
    (data_dir / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": orchestration_preset}), encoding="utf-8"
    )
    (data_dir / "seats.json").write_text(
        json.dumps({"version": 1, "picker": "decision", "seats": seats or []})
    )
    (data_dir / "decision-keys.json").write_text(
        json.dumps({"version": 1, "keys": {"gemini": "fake-key"}}), encoding="utf-8"
    )
    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "max_running": 8}), encoding="utf-8"
    )
    for item in bots:
        bdir = bots_mod.default_bots_root() / str(item["id"])
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "PERSONA.md").write_text(
            f"SECRET_PERSONA_{item['id']}: private instructions", encoding="utf-8"
        )
        (bdir / "PROFILE.md").write_text(
            f"SECRET_PROFILE_{item['id']}: private profile facts", encoding="utf-8"
        )
    return data_dir, work_dir


# ---------------------------------------------------------------------------
# 1. bots.json v2 skills contract & runtime verification
# ---------------------------------------------------------------------------


def test_bots_skills_schema_v1_rejects_and_v2_strict_validation() -> None:
    # v1 rejects skills even when empty array.
    with pytest.raises(ValueError, match="v1"):
        BotsFile.model_validate(
            {
                "version": 1,
                "bots": [
                    {
                        "id": "video",
                        "description": "视频制作",
                        "provider": "claude",
                        "account": "clean-1",
                        "model": "sonnet",
                        "skills": [],
                    }
                ],
            }
        )

    # v2 accepts multi-library skills and cross-OS root without touching disk.
    doc = BotsFile.model_validate(
        {
            "version": 2,
            "bots": [
                {
                    "id": "video",
                    "name": "视频制作师",
                    "description": "剪辑与宣传片制作",
                    "skills": [
                        {"root": "/Users/tim/lib-a", "path": "video/edit/SKILL.md"},
                        {"root": r"C:\Users\tim\lib-b", "path": "SKILL.md"},
                    ],
                },
                {
                    "id": "plain",
                    "description": "普通专家",
                },
            ],
        }
    )
    assert len(doc.bots[0].skills) == 2
    # Empty skills omitted on dump (matches Rust skip_serializing_if = "Vec::is_empty").
    assert "skills" not in doc.bots[1].model_dump()

    # Reject invalid structures: traversal, backslashes, leading slash, drive in path, non-SKILL.md, extra field.
    bad_entries: list[dict[str, Any]] = [
        {"root": "relative/lib", "path": "video/SKILL.md"},
        {"root": "/lib/../etc", "path": "video/SKILL.md"},
        {"root": " /lib ", "path": "video/SKILL.md"},
        {"root": "/lib", "path": "/video/SKILL.md"},
        {"root": "/lib", "path": "video\\SKILL.md"},
        {"root": "/lib", "path": "../SKILL.md"},
        {"root": "/lib", "path": "video/./SKILL.md"},
        {"root": "/lib", "path": "C:video/SKILL.md"},
        {"root": "/lib", "path": "video/README.md"},
        {"root": "/lib", "path": "video/skill.md"},
        {"root": "/lib", "path": "video/SKILL.md", "extra": True},
    ]
    for entry in bad_entries:
        with pytest.raises(ValueError):
            BotSkillRef.model_validate(entry)

    # Reject duplicates including trailing-slash normalized roots.
    with pytest.raises(ValueError, match="duplicate"):
        BotConfig.model_validate(
            {
                "id": "video",
                "description": "剪辑",
                "skills": [
                    {"root": "/Users/tim/lib", "path": "video/SKILL.md"},
                    {"root": "/Users/tim/lib/", "path": "video/SKILL.md"},
                ],
            }
        )

    # Reject > MAX_SKILLS (32).
    with pytest.raises(ValueError):
        BotConfig.model_validate(
            {
                "id": "video",
                "description": "剪辑",
                "skills": [
                    {"root": "/Users/tim/lib", "path": f"s{i}/SKILL.md"}
                    for i in range(MAX_SKILLS + 1)
                ],
            }
        )


def test_verify_bot_skills_runtime_checks_and_context_injection(tmp_path: Path) -> None:
    lib_a = tmp_path / "lib-a"
    skill_dir = lib_a / "video" / "edit"
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text("# Video Edit Skill\nUse ffmpeg.\n", encoding="utf-8")

    # Escaping symlink outside library root must be rejected.
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    escape_dir = lib_a / "escape"
    escape_dir.mkdir(parents=True)
    escape_link = escape_dir / "SKILL.md"
    escape_link.symlink_to(outside)

    # Directory named SKILL.md (not regular file) must be rejected.
    dir_skill = lib_a / "dir-skill" / "SKILL.md"
    dir_skill.mkdir(parents=True)

    # Valid skill passes and injects canonical entry path + non-escalating instructions.
    ok_bot = BotConfig.model_validate(
        {
            "id": "video",
            "description": "视频制作",
            "references": ["https://example.test/ref"],
            "skills": [{"root": str(lib_a), "path": "video/edit/SKILL.md"}],
            "dir": str(tmp_path / "bot-home"),
        }
    )
    (tmp_path / "bot-home").mkdir(parents=True)
    resolved = verify_bot_skills(ok_bot)
    assert len(resolved) == 1
    assert resolved[0].entry_path == str(skill_file.resolve())

    context = build_bot_context(ok_bot, resolved_skills=resolved)
    assert "<skills>" in context
    assert str(skill_file.resolve()) in context
    assert "<references>" in context
    assert "不授予额外权限" in context
    assert "相对该技能目录解析" in context

    # Missing, cross-OS, escaping symlink, and non-regular file are ALL listed in one error.
    bad_bot = BotConfig.model_validate(
        {
            "id": "video",
            "description": "视频制作",
            "skills": [
                {"root": str(lib_a), "path": "missing/SKILL.md"},
                {"root": str(lib_a), "path": "escape/SKILL.md"},
                {"root": str(lib_a), "path": "dir-skill/SKILL.md"},
                {"root": r"C:\Users\tim\win-lib", "path": "win/SKILL.md"},
            ],
        }
    )
    with pytest.raises(ValueError) as exc_info:
        verify_bot_skills(bad_bot)
    msg = str(exc_info.value)
    assert "missing/SKILL.md" in msg
    assert "escape/SKILL.md" in msg
    assert "dir-skill/SKILL.md" in msg
    assert "win/SKILL.md" in msg


# ---------------------------------------------------------------------------
# 2. Specialist naming & disambiguation
# ---------------------------------------------------------------------------


def test_resolve_bot_identifier_by_id_unique_name_and_disambiguation(tmp_path: Path) -> None:
    (tmp_path / "bots.json").write_text(
        json.dumps(
            {
                "version": 2,
                "bots": [
                    {"id": "steward", "name": "总管", "description": "旧总管"},
                    {"id": "video", "name": "视频制作师", "description": "做宣传片"},
                    {"id": "design-a", "name": "设计师", "description": "UI"},
                    {"id": "design-b", "name": "设计师", "description": "品牌"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert resolve_bot_identifier("video", tmp_path).id == "video"
    assert resolve_bot_identifier("视频制作师", tmp_path).id == "video"
    assert resolve_bot_identifier("design-a", tmp_path).id == "design-a"

    with pytest.raises(ValueError, match="ambiguous"):
        resolve_bot_identifier("设计师", tmp_path)
    with pytest.raises(ValueError, match="Unknown specialist"):
        resolve_bot_identifier("不存在的专家", tmp_path)
    with pytest.raises(ValueError, match="retired"):
        resolve_bot_identifier("steward", tmp_path)


# ---------------------------------------------------------------------------
# 3. Non-T3 discovery, recommend_seat, start_agent direct specialist execution,
#    skills re-verification on resume & queued continuation, and history import
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_t3_discovery_recommend_and_start_agent_direct_specialist_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    lib_dir = tmp_path / "skills-lib"
    (lib_dir / "video" / "edit").mkdir(parents=True)
    skill_path = lib_dir / "video" / "edit" / "SKILL.md"
    skill_path.write_text("# Edit Skill\n", encoding="utf-8")

    data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[
            {
                "id": "video",
                "name": "视频制作师",
                "description": "负责宣传片剪辑与录屏脚本",
                "skills": [{"root": str(lib_dir), "path": "video/edit/SKILL.md"}],
            }
        ],
        seats=[
            {
                "id": "writer-easy",
                "kind": "custom",
                "role": "通用实现",
                "description": "常规代码修改",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                "account": "claude-clean",
                "model": "sonnet",
            }
        ],
    )

    def _choose(_key: str, choice: Choice) -> ChoiceAnswer:
        # Public discovery must NOT leak private persona/profile materials.
        for desc in choice.options.values():
            assert "SECRET_PERSONA_video" not in desc
            assert "SECRET_PROFILE_video" not in desc
        assert "bot:video" in choice.options
        assert "custom:通用实现" in choice.options
        return ChoiceAnswer(
            choice="bot:video",
            probabilities={"bot:video": 0.92, "custom:通用实现": 0.08},
            confidence=0.92,
        )

    fake_client = _FakeDecisionClient(_choose)
    _patch_decision_client(monkeypatch, fake_client)

    from agentnave.seat_recommendation import recommend

    path = data_dir / "orchestration.json"
    original = path.read_text()
    path.write_text(json.dumps({**json.loads(original), "auto_specialists": False}))
    host = Host(name="codex", source="env")
    ordinary = await recommend("宣传片", "read", host, frozenset())
    named = await recommend("宣传片", "read", host, frozenset(), bot="video")
    assert ordinary.bot is None and ordinary.seat == "writer-easy"
    assert named.bot == "video" and named.seat == "writer-easy"
    assert not fake_client.requests
    path.write_text(original)

    async with Client(mcp) as client:
        # 1) recommend_seat recommends specialist+seat WITHOUT starting anything.
        rec_res = await client.call_tool(
            "recommend_seat",
            {"task": "给这个版本做一条宣传片", "access": "write"},
        )
        assert not rec_res.is_error
        rec = _payload(rec_res.structured_content)
        assert rec["bot"] == "video"
        assert rec["seat"] == "writer-easy"
        assert rec["account"] == "claude-clean"
        assert rec["account_kind"] == "clean"
        assert _read_traces(trace_file) == []  # nothing started!

        # 2) start_agent(seat="auto") matches specialist and launches DIRECTLY in clean env.
        start_res = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"prompt": "给这个版本做一条宣传片", "access": "write", "seat": "auto"}],
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-phase3-1",
            },
        )
        assert not start_res.is_error
        started = _payload(start_res.structured_content)
        assert started["bot"] == "video"
        assert started["account"] == "claude-clean"
        assert started["account_kind"] == "clean"
        assert started["seat"] == "writer-easy"
        assert started.get("reason") != "native_seat"
        assert started["recommendation"]["bot"] == "video"

        traces = _read_traces(trace_file)
        assert len(traces) == 1
        assert str(skill_path.resolve()) in traces[0]["head"]
        assert "SECRET_PERSONA_video" in traces[0]["head"]

        # 3) start_agent refuses cross-identity resume of a specialist session.
        wait_updates = cast(list[dict[str, Any]], started["wait"]["updates"])
        bot_session_id = wait_updates[0]["session_id"]
        bad_resume = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "prompt": "继续",
                        "session_id": bot_session_id,
                        "access": "write",
                    }
                ],
                "manager_session_id": "boss-phase3-1",
            },
        )
        assert bad_resume.is_error
        assert "start_bot" in str(bad_resume.content)

        # 4) Delete skill file -> immediate resume via start_bot is blocked and does NOT run!
        skill_path.unlink()
        blocked_resume = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "prompt": "继续剪辑",
                "session_id": bot_session_id,
                "access": "write",
                "manager_session_id": "boss-phase3-1",
            },
        )
        assert blocked_resume.is_error
        assert "video/edit/SKILL.md" in str(blocked_resume.content)
        assert len(_read_traces(trace_file)) == 1

        # 5) History import (tray private client) is NOT blocked by missing skills!
        monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
        import_res = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "video",
                "seat": "writer-easy",
                "raw_text": "历史剪辑记录：导出用 60fps。",
                "wait": True,
                "manager_session_id": "tray-import-1",
            },
        )
        assert not import_res.is_error
        assert len(_read_traces(trace_file)) == 2
        assert "<skills>" not in _read_traces(trace_file)[1]["head"]

    # Verify seat-picks recorded specialist pick without crashing.
    picks_dir = data_dir / "seat-picks"
    assert any(picks_dir.glob("*.jsonl"))


@pytest.mark.asyncio
async def test_queued_continuation_reverifies_skills_and_blocks_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    lib_dir = tmp_path / "skills-lib"
    (lib_dir / "qa").mkdir(parents=True)
    skill_path = lib_dir / "qa" / "SKILL.md"
    skill_path.write_text("# QA Skill\n", encoding="utf-8")

    _data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[
            {
                "id": "qa",
                "name": "测试专家",
                "description": "自动化测试",
                "skills": [{"root": str(lib_dir), "path": "qa/SKILL.md"}],
            }
        ],
        seats=[
            {
                "id": "read-seat",
                "kind": "custom",
                "role": "代码侦察",
                "description": "只读分析",
                "access": "read",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            }
        ],
    )

    async with Client(mcp) as client:
        started_res = await client.call_tool(
            "start_bot",
            {
                "bot": "qa",
                "seat": "read-seat",
                "prompt": "SLEEP:0.4 检查测试",
                "cwd": str(work_dir),
                "access": "read",
                "wait": False,
                "manager_session_id": "boss-q-1",
            },
        )
        assert not started_res.is_error
        inv_id = _payload(started_res.structured_content)["invocation_id"]

        # Queue a follow-up turn, then delete the skill before the first turn settles.
        q_res = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": inv_id,
                "message": "再检查边界用例",
                "mode": "queue",
                "manager_session_id": "boss-q-1",
            },
        )
        assert not q_res.is_error
        skill_path.unlink()

        wait_res = await client.call_tool(
            "wait",
            {"ids": [inv_id], "wait_seconds": 270, "manager_session_id": "boss-q-1"},
        )
        assert not wait_res.is_error
        # Queued continuation must be voided because skill became missing; only 1 turn ran!
        updates = cast(list[dict[str, Any]], _payload(wait_res.structured_content)["updates"])
        assert updates[0]["status"] == "succeeded"
        assert updates[0].get("voided_queue"), f"expected voided_queue, got {updates[0]}"
        assert len(_read_traces(trace_file)) == 1


@pytest.mark.asyncio
async def test_non_t3_blocked_specialist_decision_failure_and_mixed_batch_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    # Initialize a real git repo for automatic write isolation test.
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=work_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=work_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=work_dir, check=True, capture_output=True
    )
    (work_dir / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=work_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=work_dir, check=True, capture_output=True)

    # 1) Blocked specialist (its bound clean account was removed) still appears in decision pool;
    #    picking it reports blocked (no_candidates), NEVER falls back to normal seat!
    _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[
            {
                "id": "video",
                "name": "视频制作师",
                "description": "做宣传片",
                "provider": "claude",
                "account": "claude-clean",
                "model": "sonnet",
            }
        ],
        seats=[
            {
                "id": "writer-easy",
                "kind": "custom",
                "role": "通用实现",
                "description": "写代码",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            }
        ],
        accounts=[],  # binding is broken -> specialist blocked, normal seat still usable!
    )

    blocked_client = _FakeDecisionClient(
        lambda _k, choice: ChoiceAnswer(choice="bot:video", probabilities={"bot:video": 0.9})
    )
    _patch_decision_client(monkeypatch, blocked_client)
    async with Client(mcp) as client:
        res = await client.call_tool(
            "recommend_seat",
            {"task": "做宣传片", "access": "write"},
        )
        assert res.is_error
        assert "no_candidates" in str(res.content)
        assert "video" in str(res.content)

    # 2) Decision model failure MUST NOT masquerade as "no match".
    failing_client = _FakeDecisionClient(
        lambda _k, _c: ChoiceAnswer("writer-easy"),
        fail_all=DecisionError("network", "upstream timeout"),
    )
    _patch_decision_client(monkeypatch, failing_client)
    async with Client(mcp) as client:
        res = await client.call_tool(
            "recommend_seat",
            {"task": "做宣传片", "access": "write"},
        )
        assert res.is_error
        assert "network" in str(res.content)
        assert "no_candidates" not in str(res.content)

    # 3) Mixed batch in start_agent: normal write task + named specialist write task
    #    share earlier_writers auto-isolation!
    _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
        seats=[
            {
                "id": "writer-easy",
                "kind": "custom",
                "role": "通用实现",
                "description": "写代码",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                "account": "claude-clean",
                "model": "sonnet",
            }
        ],
    )
    async with Client(mcp) as client:
        batch_res = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"prompt": "改代码", "access": "write", "seat": "writer-easy"},
                    {
                        "prompt": "写脚本",
                        "access": "write",
                        "bot": "视频制作师",
                        "seat": "writer-easy",
                    },
                ],
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-batch-1",
            },
        )
        assert not batch_res.is_error
        results = cast(list[dict[str, Any]], _payload(batch_res.structured_content)["results"])
        assert len(results) == 2
        assert results[0].get("bot") is None
        assert results[1]["bot"] == "video"
        assert results[1]["account_kind"] == "clean"
        # Second writer in the same git checkout must have been auto-isolated!
        assert results[1].get("isolation") is not None
        assert len(_read_traces(trace_file)) == 2


# ---------------------------------------------------------------------------
# 4. T3 joint recommendation (pure T3, mixed batch, remote, child thread)
#    and start_bot server-side pinned re-verification
# ---------------------------------------------------------------------------


def _sample_t3_doc() -> T3SeatsFile:
    return T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "bosses": ["claude"],
            "seats": [
                {
                    "id": "worker-easy",
                    "kind": "worker",
                    "role": "通用实现",
                    "description": "常规代码修改",
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": [{"instance": "t3-codex", "model": "gpt-5.4"}],
                },
                {
                    "id": "explorer-easy",
                    "kind": "explorer",
                    "role": "代码侦察",
                    "description": "只读分析",
                    "access": "read",
                    "difficulty": "easy",
                    "candidates": [{"instance": "t3-codex", "model": "gpt-5.4"}],
                },
            ],
        }
    )


@pytest.mark.asyncio
async def test_t3_pure_t3_blocked_specialist_and_remote_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pure T3: no local AGN seats.
    data_dir, _ = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="claude", source="env"),
        bots=[{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
        seats=None,
        orchestration_preset="off",
    )
    doc = _sample_t3_doc()

    def probe(_inst: str, _model: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    def read_models(_inst: str) -> InstanceModels:
        return InstanceModels(driver="codex", slugs=frozenset({"gpt-5.4"}))

    # Decision model sees T3 seat AND blocked specialist placeholder; picks specialist -> unavailable!
    fake = _FakeDecisionClient(
        lambda _k, choice: ChoiceAnswer(
            choice="bot:video",
            probabilities={"bot:video": 0.91, "general:worker": 0.09},
            confidence=0.91,
        )
    )
    _patch_decision_client(monkeypatch, fake)

    res = await recommend_t3_seats(
        [T3RecommendTask(task="做一条宣传片", access="write")],
        doc,
        probe_instance=probe,
        read_models=read_models,
        host="claude",
        host_obj=Host(name="claude", source="env"),
    )
    item = res.get("results", [])[0]
    assert item["status"] == "unavailable"
    assert item.get("bot") == "video"
    assert "candidates" not in item
    assert "start_bot" not in item
    assert "AgentNave App" in item.get("reason", "")

    # Remote tasks and disabled auto-matching both exclude local specialists.
    def normal(_key: str, choice: Choice) -> ChoiceAnswer:
        assert set(choice.options) == {"general:worker", "general:explorer"}
        return ChoiceAnswer("general:worker")

    _patch_decision_client(monkeypatch, _FakeDecisionClient(normal))
    remote_res = await recommend_t3_seats(
        [T3RecommendTask(task="远端修 bug", access="write", remote=True)],
        doc,
        probe_instance=probe,
        read_models=read_models,
        host="claude",
        host_obj=Host(name="claude", source="env"),
    )
    remote_item = remote_res.get("results", [])[0]
    assert remote_item["status"] == "selected"
    assert "candidates" in remote_item
    assert "start_bot" not in remote_item

    (data_dir / "orchestration.json").write_text('{"version":1,"auto_specialists":false}')
    local = await recommend_t3_seats(
        [
            T3RecommendTask(task="做宣传片", access="read"),
            T3RecommendTask(task="点名", access="read", bot="video"),
        ],
        doc,
        probe_instance=probe,
        read_models=read_models,
        host="claude",
    )
    plain, named = local.get("results", [])
    assert plain.get("seat") == "worker-easy"
    assert named.get("bot") == "video" and named["status"] == "unavailable"

    # Naming a local specialist with remote=True is rejected!
    with pytest.raises(Exception, match="remote"):
        await recommend_t3_seats(
            [T3RecommendTask(task="远端做视频", access="write", bot="video", remote=True)],
            doc,
            probe_instance=probe,
            read_models=read_models,
            host="claude",
            host_obj=Host(name="claude", source="env"),
        )


@pytest.mark.asyncio
@pytest.mark.usefixtures("t3_main_parent")
@pytest.mark.parametrize("account", ["claude-clean", None])
async def test_t3_mixed_batch_same_host_exemption_and_start_bot_reverification(
    account: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = {"account": account} if account is not None else {}
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    # T3 main thread on host="claude" (same-CLI exemption allows claude clean seat!).
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")

    data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="claude", source="env"),
        bots=[{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
        seats=[
            {
                "id": "agn-writer",
                "kind": "custom",
                "role": "本机实现",
                "description": "本机 Claude",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                **named,
                "model": "sonnet",
            }
        ],
        orchestration_preset="decision",
    )
    doc = _sample_t3_doc()
    (data_dir / "t3-seats.json").write_text(doc.model_dump_json(), encoding="utf-8")

    # Script decision model: task 1 -> T3 worker-easy; task 2 -> specialist bot:video.
    def _choose(key: str, choice: Choice) -> ChoiceAnswer:
        if key == "role1":
            return ChoiceAnswer("general:worker", {"general:worker": 0.9, "bot:video": 0.1})
        return ChoiceAnswer("bot:video", {"bot:video": 0.95, "general:worker": 0.05})

    fake = _FakeDecisionClient(_choose)
    _patch_decision_client(monkeypatch, fake)

    def _probe_ok(_inst: str, _model: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    def _probe_factory() -> Callable[[str, str], InstanceAvailability]:
        return _probe_ok

    def _models_ok(_inst: str) -> InstanceModels:
        return InstanceModels(driver="codex", slugs=frozenset({"gpt-5.4"}))

    monkeypatch.setattr("agentnave.t3_recommend.probe_for", _probe_factory)
    monkeypatch.setattr("agentnave.t3_recommend.instance_models", _models_ok)

    async with Client(mcp) as client:
        # 1) Mixed batch over real MCP recommend_seat in T3 main thread.
        rec_res = await client.call_tool(
            "recommend_seat",
            {
                "tasks": [
                    {"task": "修复 Python 单测", "access": "write"},
                    {"task": "制作版本宣传片", "access": "write"},
                ]
            },
        )
        assert not rec_res.is_error
        rec_data = _payload(rec_res.structured_content)
        results = cast(list[dict[str, Any]], rec_data["results"])
        assert len(results) == 2

        # Item 0: normal T3 target ONLY (mutually exclusive with start_bot).
        assert results[0]["status"] == "selected"
        assert "candidates" in results[0]
        assert "start_bot" not in results[0]

        # Item 1: specialist start_bot ONLY (mutually exclusive with candidates).
        assert results[1]["status"] == "selected"
        assert "start_bot" in results[1]
        assert "candidates" not in results[1]
        assert "clientRequestId" not in results[1]
        sb = _payload(results[1]["start_bot"])
        assert sb == {
            "bot": "video",
            "seat": "agn-writer",
            "provider": "claude",
            **named,
            "model": "sonnet",
            "access": "write",
        }

        # 2) Pass start_bot args verbatim -> server re-verifies and launches cleanly!
        launch_res = await client.call_tool(
            "start_bot",
            {
                **sb,
                "prompt": "制作版本宣传片",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "t3-boss-1",
            },
        )
        assert not launch_res.is_error
        launched = _payload(launch_res.structured_content)
        assert launched["bot"] == "video"
        assert launched.get("account") == account
        assert launched.get("account_kind") == ("clean" if account else None)
        assert launched["seat"] == "agn-writer"
        assert len(_read_traces(trace_file)) == 1

        # 3) Tampered / stale pinned candidate is REJECTED by start_bot (no re-rolling, no trust!).
        tampered_res = await client.call_tool(
            "start_bot",
            {
                **sb,
                "model": "opus",  # not configured on agn-writer!
                "prompt": "制作版本宣传片",
                "cwd": str(work_dir),
                "manager_session_id": "t3-boss-1",
            },
        )
        assert tampered_res.is_error
        assert "no longer valid" in str(tampered_res.content)
        assert len(_read_traces(trace_file)) == 1

    # 4) T3 child thread hard refuses both recommend_seat and start_bot!
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:child-1")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        for tool_name, args in (
            ("recommend_seat", {"tasks": [{"task": "t", "access": "read"}]}),
            ("start_bot", {"bot": "video", "prompt": "p", "cwd": str(work_dir)}),
        ):
            refused = await client.call_tool(tool_name, args)
            assert refused.is_error
            assert "child thread" in str(refused.content)


def test_explicit_no_specialist_match_option_when_no_normal_seats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When no normal seats are usable but specialists exist, none:no_match is explicitly offered."""
    import asyncio

    from agentnave.seat_recommendation import RecommendationError, recommend

    _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
        seats=[],  # zero normal seats!
        orchestration_preset="decision",
    )
    seen_options: dict[str, str] = {}

    def _choose(_k: str, choice: Choice) -> ChoiceAnswer:
        seen_options.update(choice.options)
        return ChoiceAnswer(NO_SPECIALIST_MATCH_KEY, {NO_SPECIALIST_MATCH_KEY: 0.95})

    _patch_decision_client(monkeypatch, _FakeDecisionClient(_choose))
    with pytest.raises(RecommendationError) as exc_info:
        asyncio.run(
            recommend("普通代码重构", "write", Host(name="codex", source="env"), frozenset())
        )
    assert exc_info.value.code == "no_candidates"
    assert NO_SPECIALIST_MATCH_KEY in seen_options
    assert "bot:video" in seen_options


# ---------------------------------------------------------------------------
# 5. Effort argv regression, hard dispatch bans vs off/meetings, access guards,
#    and tool description alignment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_effort_omitted_when_unset_and_passed_when_configured_in_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seats without effort must never pass `--effort ""` to the CLI (start_bot, start_agent, resume)."""
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    _data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
        seats=[
            {
                "id": "w-no-effort",
                "kind": "custom",
                "role": "通用实现",
                "description": "不填 effort",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            },
            {
                "id": "w-high-effort",
                "kind": "custom",
                "role": "通用实现",
                "description": "显式 high effort",
                "access": "write",
                "difficulty": "hard",
                "provider": "claude",
                "model": "sonnet",
                "effort": "high",
            },
        ],
    )

    async with Client(mcp) as client:
        # 1) start_bot(bot, seat="w-no-effort") -> no --effort flag in argv.
        r1 = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "w-no-effort",
                "prompt": "首次剪辑",
                "cwd": str(work_dir),
                "access": "write",
                "wait": True,
                "manager_session_id": "boss-effort-1",
            },
        )
        assert not r1.is_error
        s1 = _payload(r1.structured_content)
        sess_id = cast(list[dict[str, Any]], s1["wait"]["updates"])[0]["session_id"]

        # 2) Resume that session -> still no --effort flag in argv.
        r2 = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "prompt": "续接剪辑",
                "session_id": sess_id,
                "access": "write",
                "wait": True,
                "manager_session_id": "boss-effort-1",
            },
        )
        assert not r2.is_error

        # 3) start_agent(bot + seat="w-no-effort") -> no --effort flag in argv.
        r3 = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "prompt": "点名写脚本",
                        "access": "write",
                        "bot": "video",
                        "seat": "w-no-effort",
                    }
                ],
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-effort-2",
            },
        )
        assert not r3.is_error

        # 4) Seat with explicit effort="high" -> --effort high IS passed.
        r4 = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "w-high-effort",
                "prompt": "精修剪辑",
                "cwd": str(work_dir),
                "access": "write",
                "wait": True,
                "manager_session_id": "boss-effort-3",
            },
        )
        assert not r4.is_error

    traces = _read_traces(trace_file)
    assert len(traces) == 4
    for idx in (0, 1, 2):
        assert "--effort" not in traces[idx]["argv"], (
            f"trace {idx} leaked --effort: {traces[idx]['argv']}"
        )
    argv_high = traces[3]["argv"]
    assert "--effort" in argv_high
    assert argv_high[argv_high.index("--effort") + 1] == "high"


@pytest.mark.asyncio
async def test_hard_dispatch_ban_vs_meetings_off_and_task_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[
            {"id": "video", "name": "视频制作师", "description": "做宣传片"},
            {
                "id": "legacy",
                "name": "旧版专员",
                "description": "保留旧绑定",
                "provider": "claude",
                "account": "claude-clean",
                "model": "sonnet",
            },
        ],
        seats=[
            {
                "id": "r-only",
                "kind": "custom",
                "role": "只读侦察",
                "description": "只读分析",
                "access": "read",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            },
            {
                "id": "w-seat",
                "kind": "custom",
                "role": "可写实现",
                "description": "写代码",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            },
        ],
        orchestration_preset="meetings",
    )

    async with Client(mcp) as client:
        # 1) In meetings-only mode: start_bot is hidden and refused, start_agent(bot=...) and
        #    recommend_seat are refused; send_to_agent stays bot-only for settling running tasks.
        listed_meetings = {t.name: t for t in (await client.list_tools()).tools}
        assert "start_bot" not in listed_meetings
        assert "only reply and cancel_queue" in (listed_meetings["send_to_agent"].description or "")
        assert "run_round" in listed_meetings
        assert "list" in listed_meetings

        sa_refused = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"prompt": "做视频", "access": "write", "bot": "legacy"}],
                "cwd": str(work_dir),
                "manager_session_id": "boss-m-1",
            },
        )
        assert sa_refused.is_error
        assert "meetings-only" in str(sa_refused.content)
        assert "start_bot" not in str(sa_refused.content)

        sb_meetings_refused = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "w-seat",
                "prompt": "只开会档不能绕过",
                "cwd": str(work_dir),
                "access": "write",
                "manager_session_id": "boss-m-1",
            },
        )
        assert sb_meetings_refused.is_error
        assert "meetings-only" in str(sb_meetings_refused.content)

        rec_refused = await client.call_tool(
            "recommend_seat", {"task": "做视频", "access": "write"}
        )
        assert rec_refused.is_error
        assert "not_enabled" in str(rec_refused.content)

        history_ok = await client.call_tool("list", {"manager_session_id": "boss-m-1"})
        assert not history_ok.is_error

        # 2) Switch to off mode (normal auto-dispatch simply off, NOT meetings-only):
        #    start_bot is published WITHOUT enum and allows direct naming by unique display name,
        #    including write tasks on a seat with a legacy read hint.
        (data_dir / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": "off"}), encoding="utf-8"
        )
        listed_off = {t.name: t for t in (await client.list_tools()).tools}
        assert "start_bot" in listed_off
        bot_prop = _payload(listed_off["start_bot"].input_schema["properties"])["bot"]
        assert "enum" not in bot_prop

        named_write = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "r-only",
                "prompt": "指定写入",
                "wait": True,
                "cwd": str(work_dir),
                "access": "write",
                "manager_session_id": "boss-m-1",
            },
        )
        assert not named_write.is_error, named_write.content

        # Direct start_bot on a writable seat in off mode succeeds (and accepts unique display name).
        direct_ok = await client.call_tool(
            "start_bot",
            {
                "bot": "视频制作师",
                "seat": "w-seat",
                "prompt": "直接点名剪辑",
                "cwd": str(work_dir),
                "access": "write",
                "wait": True,
                "manager_session_id": "boss-m-1",
            },
        )
        assert not direct_ok.is_error
        assert len(_read_traces(trace_file)) == 2

        # 3) Hard dispatch ban in members.json (modes.task = {}) blocks BOTH explicit seat
        #    AND legacy-bound start_bot!
        (data_dir / "members.json").write_text(
            json.dumps({"version": 1, "clis": {}, "modes": {"task": {}}}), encoding="utf-8"
        )
        banned_seat = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "w-seat",
                "prompt": "被禁派发",
                "cwd": str(work_dir),
                "access": "write",
                "manager_session_id": "boss-m-2",
            },
        )
        assert banned_seat.is_error
        assert "disabled" in str(banned_seat.content)

        banned_legacy = await client.call_tool(
            "start_bot",
            {
                "bot": "legacy",
                "prompt": "旧绑定也不能绕过硬禁止",
                "cwd": str(work_dir),
                "access": "read",
                "manager_session_id": "boss-m-2",
            },
        )
        assert banned_legacy.is_error
        assert "disabled" in str(banned_legacy.content)
        assert len(_read_traces(trace_file)) == 2


@pytest.mark.asyncio
@pytest.mark.usefixtures("t3_main_parent")
async def test_tool_descriptions_reflect_specialist_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-desc")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")
    data_dir, _work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="claude", source="env"),
        bots=[{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
        seats=[],
        orchestration_preset="decision",
    )
    (data_dir / "t3-seats.json").write_text(_sample_t3_doc().model_dump_json(), encoding="utf-8")

    async with Client(mcp) as client:
        listed = {t.name: t for t in (await client.list_tools()).tools}
        rec_desc = listed["recommend_seat"].description or ""
        assert "start_bot" in rec_desc
        assert "delegate_task" in rec_desc
        assert "remote" in rec_desc

        sb_tool = listed["start_bot"]
        assert "unique display name" in (sb_tool.description or "")
        bot_prop = _payload(sb_tool.input_schema["properties"])["bot"]
        assert "enum" not in bot_prop
        assert "unique display name" in str(bot_prop["description"])


@pytest.mark.asyncio
@pytest.mark.usefixtures("t3_main_parent")
async def test_review_fixes_batch_legacy_same_host_skip_and_t3_image_exemption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover review findings: batch legacy bot parity, non-T3 legacy skip, and T3 image exemption."""
    from agentnave.bot_seats import evaluate_legacy_binding

    trace_file = _install_fake_claude(tmp_path, monkeypatch)

    # 1) Decision-mode batch with legacy-bound bot omitting seat & access succeeds (matches single).
    data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[
            {
                "id": "legacy",
                "name": "旧版专员",
                "description": "保留旧绑定",
                "provider": "claude",
                "account": "claude-clean",
                "model": "sonnet",
            }
        ],
        seats=[
            {
                "id": "w-seat",
                "kind": "custom",
                "role": "通用实现",
                "description": "写代码",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            }
        ],
        orchestration_preset="decision",
    )
    async with Client(mcp) as client:
        batch_res = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"prompt": "任务A", "seat": "w-seat", "access": "read"},
                    {"prompt": "任务B", "bot": "legacy"},  # omits seat & access!
                ],
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-legacy-batch",
            },
        )
        assert not batch_res.is_error
        results = cast(list[dict[str, Any]], _payload(batch_res.structured_content)["results"])
        assert len(results) == 2
        assert results[1]["bot"] == "legacy"
        assert results[1]["account"] == "claude-clean"
        assert len(_read_traces(trace_file)) == 2

    # 2) Non-T3 host_cli_mode == "skip" blocks a same-host legacy-bound bot.
    (data_dir / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": "decision", "host_cli": {"claude": "skip"}}),
        encoding="utf-8",
    )
    legacy_cfg = bots_mod.find_bot("legacy", data_dir)
    target, reason = evaluate_legacy_binding(
        legacy_cfg, Host(name="claude", source="env"), frozenset(), root=data_dir
    )
    assert target is None
    assert reason is not None and "host's own CLI" in reason

    # 3) T3 main thread exempts a same-host local image seat for specialist recommendation & start_bot.
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-img")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")
    t3.reset_t3_mode_cache()
    _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="claude", source="env"),
        bots=[{"id": "artist", "name": "插画师", "description": "生成宣传插画"}],
        seats=[
            {
                "id": "image-generator",
                "kind": "image",
                "role": "插画",
                "description": "生图",
                "access": "write",
                "provider": "claude",
                "model": "sonnet",
            }
        ],
        orchestration_preset="decision",
    )
    (data_dir / "t3-seats.json").write_text(_sample_t3_doc().model_dump_json(), encoding="utf-8")

    def _img_probe(_inst: str, _model: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    def _img_probe_factory() -> Callable[[str, str], InstanceAvailability]:
        return _img_probe

    monkeypatch.setattr("agentnave.t3_recommend.probe_for", _img_probe_factory)

    async with Client(mcp) as client:
        t3_img_rec = await client.call_tool(
            "recommend_seat",
            {
                "tasks": [
                    {
                        "task": "画一张封面图",
                        "access": "write",
                        "bot": "artist",
                        "seat": "image-generator",
                    }
                ]
            },
        )
        assert not t3_img_rec.is_error
        img_item = _payload(t3_img_rec.structured_content)["results"][0]
        assert img_item["status"] == "selected"
        assert img_item["start_bot"]["seat"] == "image-generator"
        assert img_item["start_bot"]["provider"] == "claude"

        img_start = await client.call_tool(
            "start_bot",
            {
                **img_item["start_bot"],
                "prompt": "画一张封面图",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "t3-img-boss",
            },
        )
        assert not img_start.is_error
        assert _payload(img_start.structured_content)["seat"] == "image-generator"


@pytest.mark.asyncio
@pytest.mark.usefixtures("t3_main_parent")
async def test_legacy_direct_execution_enforces_same_host_skip_and_keeps_exemptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct start_bot and start_agent (single & batch) must share legacy same-host skip &
    platform checks while keeping cross-origin accounts, T3 main exemption, and tray import."""
    from agentnave.bot_seats import resolve_bot_execution_target

    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    clean_same = tmp_path / "clean-same"
    clean_other = tmp_path / "clean-other"
    other_origin = tmp_path / "origin-acct-b"
    clean_agy = tmp_path / "clean-agy"
    for folder in (clean_same, clean_other, other_origin, clean_agy):
        folder.mkdir(parents=True, exist_ok=True)

    data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="claude", source="env"),
        bots=[
            {
                "id": "legacy-same",
                "name": "同源旧绑定",
                "description": "共享默认 Claude 原账号",
                "provider": "claude",
                "account": "claude-same",
                "model": "sonnet",
            },
            {
                "id": "legacy-other",
                "name": "跨源旧绑定",
                "description": "共享另一原账号 acct-b",
                "provider": "claude",
                "account": "claude-other",
                "model": "sonnet",
            },
            {
                "id": "legacy-agy",
                "name": "Agy旧绑定",
                "description": "Windows 平台受限验证",
                "provider": "antigravity",
                "account": "agy-clean",
                "model": "gemini-3-pro",
            },
        ],
        seats=[
            {
                "id": "w-other",
                "kind": "custom",
                "role": "通用实现",
                "description": "跨原账号 Claude 席位",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                "account": "claude-other",
                "model": "sonnet",
            }
        ],
        orchestration_preset="decision",
        accounts=[
            {
                "id": "acct-b",
                "provider": "claude",
                "label": "Account B",
                "dir": str(other_origin),
                "managed": True,
            },
            {
                "id": "claude-same",
                "provider": "claude",
                "label": "Clean Same",
                "dir": str(clean_same),
                "managed": True,
                "kind": "clean",
                "shares": None,
            },
            {
                "id": "claude-other",
                "provider": "claude",
                "label": "Clean Other",
                "dir": str(clean_other),
                "managed": True,
                "kind": "clean",
                "shares": "acct-b",
            },
            {
                "id": "agy-clean",
                "provider": "antigravity",
                "label": "Clean Agy",
                "dir": str(clean_agy),
                "managed": True,
                "kind": "clean",
                "shares": None,
            },
        ],
    )
    (data_dir / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": "decision", "host_cli": {"claude": "skip"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())

    async with Client(mcp) as client:
        # 1) Negative: non-T3 host_cli[claude]="skip" blocks same-origin legacy bot on
        #    start_bot, start_agent single, and start_agent batch alike (0 launches).
        sb_skip = await client.call_tool(
            "start_bot",
            {
                "bot": "legacy-same",
                "prompt": "应被同源 skip 拦下",
                "cwd": str(work_dir),
                "manager_session_id": "boss-skip-1",
            },
        )
        assert sb_skip.is_error
        assert "host's own CLI" in str(sb_skip.content)

        sa_single_skip = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"prompt": "单派也应拦下", "bot": "legacy-same"}],
                "cwd": str(work_dir),
                "manager_session_id": "boss-skip-1",
            },
        )
        assert sa_single_skip.is_error
        assert "host's own CLI" in str(sa_single_skip.content)
        assert len(_read_traces(trace_file)) == 0

        sa_batch = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"prompt": "跨源旧绑定应放行", "bot": "legacy-other"},
                    {"prompt": "同源旧绑定批内也应拦下", "bot": "legacy-same"},
                ],
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-skip-2",
            },
        )
        assert not sa_batch.is_error
        batch_results = cast(list[dict[str, Any]], _payload(sa_batch.structured_content)["results"])
        assert batch_results[0]["bot"] == "legacy-other"
        assert batch_results[0]["account"] == "claude-other"
        assert batch_results[1]["status"] == "not_started"
        assert "host's own CLI" in str(batch_results[1]["error"]["message"])
        w_batch = await client.call_tool(
            "wait",
            {
                "ids": [batch_results[0]["invocation_id"]],
                "wait_seconds": 270,
                "manager_session_id": "boss-skip-2",
            },
        )
        assert not w_batch.is_error
        assert len(_read_traces(trace_file)) == 1

        # 2) Allow: cross-origin legacy bot via start_bot succeeds under host_cli[claude]="skip".
        sb_other_ok = await client.call_tool(
            "start_bot",
            {
                "bot": "legacy-other",
                "prompt": "跨原账号允许执行",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "boss-skip-3",
            },
        )
        assert not sb_other_ok.is_error
        assert _payload(sb_other_ok.structured_content)["account"] == "claude-other"
        assert len(_read_traces(trace_file)) == 2

        # 3) Allow: tray private import of same-origin legacy bot still succeeds under skip.
        monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
        import_ok = await client.call_tool(
            "bot_memory_action",
            {
                "action": "start_import",
                "bot": "legacy-same",
                "raw_text": "历史经验：保持简洁。",
                "wait": True,
                "manager_session_id": "tray-skip-import",
            },
        )
        assert not import_ok.is_error
        assert len(_read_traces(trace_file)) == 3
        monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", raising=False)

    # 4) Allow: T3 main thread exempts same-origin legacy bot even under host_cli[claude]="skip".
    (data_dir / "t3-seats.json").write_text(_sample_t3_doc().model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-legacy-exempt")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        t3_ok = await client.call_tool(
            "start_bot",
            {
                "bot": "legacy-same",
                "prompt": "T3 主线程豁免同源 skip",
                "cwd": str(work_dir),
                "wait": True,
                "manager_session_id": "t3-skip-exempt",
            },
        )
        assert not t3_ok.is_error
        assert _payload(t3_ok.structured_content)["account"] == "claude-same"
        assert len(_read_traces(trace_file)) == 4

    # 5) Platform guard: Windows rejects Antigravity clean legacy binding on direct execution.
    agy_bot = bots_mod.find_bot("legacy-agy", data_dir)
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(ValueError, match="Antigravity clean accounts are unsupported on Windows"):
        resolve_bot_execution_target(
            agy_bot,
            seat=None,
            host=Host(name="codex", source="env"),
            excluded=frozenset(),
            root=data_dir,
        )


# ---------------------------------------------------------------------------
# 8. First-round review regressions: D2 resume seat-access recheck,
#    S1/S-2 local seat discovery dedup, D-1 auto-match field conflicts,
#    and D-2 batch same-seat fallback without re-rolling.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resume_uses_task_access_when_seat_omitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy read hints do not prevent a follow-up from implementing."""
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    _data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[{"id": "reader", "name": "只读专家", "description": "排查代码"}],
        seats=[
            {
                "id": "r-seat",
                "kind": "custom",
                "role": "只读排查",
                "description": "只读分析",
                "access": "read",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            }
        ],
        orchestration_preset="decision",
    )

    async with Client(mcp) as client:
        first = await client.call_tool(
            "start_bot",
            {
                "bot": "reader",
                "seat": "r-seat",
                "prompt": "首轮只读分析",
                "cwd": str(work_dir),
                "access": "read",
                "wait": True,
                "manager_session_id": "boss-d2",
            },
        )
        assert not first.is_error, first.content
        first_payload = _payload(first.structured_content)
        wait_block = _payload(first_payload["wait"])
        updates = cast(list[dict[str, Any]], wait_block["updates"])
        session_id = str(updates[0]["session_id"])
        assert session_id

        # An explicitly authorized implementation can continue in this session.
        escalated = await client.call_tool(
            "start_bot",
            {
                "bot": "reader",
                "session_id": session_id,
                "prompt": "尝试提权写入",
                "access": "write",
                "wait": True,
                "manager_session_id": "boss-d2",
            },
        )
        assert not escalated.is_error, escalated.content
        assert len(_read_traces(trace_file)) == 2

        # Positive: omitting seat with access="read" still resumes cleanly.
        resumed_ok = await client.call_tool(
            "start_bot",
            {
                "bot": "reader",
                "session_id": session_id,
                "prompt": "继续只读分析",
                "access": "read",
                "wait": True,
                "manager_session_id": "boss-d2",
            },
        )
        assert not resumed_ok.is_error, resumed_ok.content
        assert len(_read_traces(trace_file)) == 3


@pytest.mark.asyncio
async def test_local_seat_discovery_uses_shared_catalog_in_file_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1/S-2: off/T3 local seat discovery includes enabled groups and custom cards."""
    from agentnave.bot_seats import list_specialist_local_seats

    _install_fake_claude(tmp_path, monkeypatch)
    host = Host(name="codex", source="env")
    data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=host,
        bots=[{"id": "coder", "name": "实现专家", "description": "写代码"}],
        seats=[
            {
                "id": "r-only",
                "kind": "custom",
                "role": "只读席位",
                "description": "只读",
                "access": "read",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            }
        ],
        orchestration_preset="off",
    )
    worker = {
        "id": "worker-easy",
        "kind": "worker",
        "role": "通用执行",
        "description": "写代码",
        "access": "write",
        "difficulty": "easy",
        "provider": "claude",
        "model": "sonnet",
    }
    catalog = json.loads((data_dir / "seats.json").read_text())
    catalog["seats"].append(worker)
    (data_dir / "seats.json").write_text(json.dumps(catalog))
    usable, _unusable = list_specialist_local_seats(
        host, frozenset(), access="write", root=data_dir
    )
    assert [opt.seat_id for opt in usable] == ["r-only", "worker-easy"]

    # Matches actual start_bot execution on worker-easy.
    async with Client(mcp) as client:
        ok = await client.call_tool(
            "start_bot",
            {
                "bot": "coder",
                "seat": "worker-easy",
                "prompt": "修改代码",
                "cwd": str(work_dir),
                "access": "write",
                "wait": True,
                "manager_session_id": "boss-s1",
            },
        )
        assert not ok.is_error, ok.content

    # 2) Discovery follows card order.
    (data_dir / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": [
                    {
                        "id": "custom-w",
                        "kind": "custom",
                        "role": "自定义可写",
                        "description": "自定义可写席位",
                        "access": "write",
                        "difficulty": "easy",
                        "provider": "claude",
                        "model": "sonnet",
                    },
                    worker,
                ],
            }
        ),
        encoding="utf-8",
    )
    usable_merged, _unusable_merged = list_specialist_local_seats(
        host, frozenset(), access="write", root=data_dir
    )
    assert [opt.seat_id for opt in usable_merged] == ["custom-w", "worker-easy"]


@pytest.mark.asyncio
async def test_auto_matched_specialist_rejects_unhonorable_explicit_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1: auto-matched specialist must reject provider_options/account/conversation_id."""
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[{"id": "video", "name": "视频专家", "description": "剪辑视频"}],
        seats=[
            {
                "id": "w-seat",
                "kind": "custom",
                "role": "可写实现",
                "description": "写代码",
                "access": "write",
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            }
        ],
        orchestration_preset="decision",
    )
    work_dir = tmp_path / "work"

    def choose_video(_key: str, q: Choice) -> ChoiceAnswer:
        pick = next(opt for opt in q.options if opt.startswith("bot:video"))
        return ChoiceAnswer(choice=pick)

    fake_client = _FakeDecisionClient(choose_video)
    _patch_decision_client(monkeypatch, fake_client)

    async with Client(mcp) as client:
        for extra_field, extra_value in (
            ("provider_options", {"model": "opus"}),
            ("account", "claude-clean"),
            ("conversation_id", "conv-123"),
        ):
            res = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "prompt": "剪辑视频",
                            "seat": "auto",
                            "access": "write",
                            extra_field: extra_value,
                        }
                    ],
                    "cwd": str(work_dir),
                    "manager_session_id": "boss-d1-single",
                },
            )
            assert res.is_error, f"Expected error for {extra_field}"
            assert extra_field in str(res.content)
            assert "auto-matched specialist" in str(res.content)

        # Batch auto-matched item with provider_options or account fails cleanly per-item.
        batch_res = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "prompt": "剪辑视频 A",
                        "access": "write",
                        "provider_options": {"model": "opus"},
                    },
                    {
                        "prompt": "剪辑视频 B",
                        "access": "write",
                        "account": "claude-clean",
                    },
                ],
                "cwd": str(work_dir),
                "manager_session_id": "boss-d1-batch",
            },
        )
        assert not batch_res.is_error, batch_res.content
        results = cast(list[dict[str, Any]], _payload(batch_res.structured_content)["results"])
        assert results[0]["status"] == "not_started"
        assert "provider_options" in str(results[0]["error"]["message"])
        assert results[1]["status"] == "not_started"
        assert "account" in str(results[1]["error"]["message"])
        assert _read_traces(trace_file) == []


@pytest.mark.asyncio
async def test_batch_auto_matched_specialist_falls_back_on_same_seat_without_reroll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-2: batch auto-matched items on same seat fall back when concurrency fills; pinned start_bot still fails."""
    _install_fake_claude(tmp_path, monkeypatch)

    orig_1 = tmp_path / "orig-1"
    orig_2 = tmp_path / "orig-2"
    clean_1 = tmp_path / "clean-1"
    clean_2 = tmp_path / "clean-2"
    for p in (orig_1, orig_2, clean_1, clean_2):
        p.mkdir(parents=True, exist_ok=True)

    data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=[{"id": "video", "name": "视频专家", "description": "剪辑视频"}],
        seats=[
            {
                "id": "w-seat",
                "kind": "custom",
                "role": "只读排查",
                "description": "排查分析",
                "access": "read",
                "difficulty": "easy",
                "provider": "claude",
                "account": "clean-1",
                "model": "sonnet",
                "fallbacks": [
                    {"provider": "claude", "account": "clean-2", "model": "sonnet"},
                ],
            }
        ],
        orchestration_preset="decision",
        accounts=[
            {
                "id": "orig-1",
                "provider": "claude",
                "label": "Orig 1",
                "dir": str(orig_1),
                "managed": True,
                "shares": None,
            },
            {
                "id": "orig-2",
                "provider": "claude",
                "label": "Orig 2",
                "dir": str(orig_2),
                "managed": True,
                "shares": None,
            },
            {
                "id": "clean-1",
                "provider": "claude",
                "label": "Clean 1",
                "dir": str(clean_1),
                "managed": True,
                "kind": "clean",
                "shares": "orig-1",
            },
            {
                "id": "clean-2",
                "provider": "claude",
                "label": "Clean 2",
                "dir": str(clean_2),
                "managed": True,
                "kind": "clean",
                "shares": "orig-2",
            },
        ],
    )
    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "max_running": 8, "account_concurrency": {"claude": 1}}),
        encoding="utf-8",
    )

    def choose_video(_key: str, q: Choice) -> ChoiceAnswer:
        pick = next(opt for opt in q.options if opt.startswith("bot:video"))
        return ChoiceAnswer(choice=pick)

    fake_client = _FakeDecisionClient(choose_video)
    _patch_decision_client(monkeypatch, fake_client)

    async with Client(mcp) as client:
        batch = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"prompt": "剪辑片段 1 SLEEP:0.6", "access": "read"},
                    {"prompt": "剪辑片段 2 SLEEP:0.6", "access": "read"},
                ],
                "cwd": str(work_dir),
                "manager_session_id": "boss-d2-batch",
            },
        )
        assert not batch.is_error, batch.content
        results = cast(list[dict[str, Any]], _payload(batch.structured_content)["results"])
        assert results[0].get("invocation_id") and results[0]["account"] == "clean-1"
        assert results[1].get("invocation_id") and results[1]["account"] == "clean-2"
        assert results[1].get("seat_fallback") is not None

        # Negative: direct start_bot with pinned primary candidate still fails when clean-1 is full.
        pinned_fail = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "w-seat",
                "provider": "claude",
                "account": "clean-1",
                "model": "sonnet",
                "prompt": "固定主候选不可静默切换",
                "cwd": str(work_dir),
                "access": "read",
                "manager_session_id": "boss-d2-pinned",
            },
        )
        assert pinned_fail.is_error
        assert "currently unavailable" in str(pinned_fail.content)

        waited = await client.call_tool(
            "wait",
            {
                "ids": [results[0]["invocation_id"], results[1]["invocation_id"]],
                "wait_seconds": 270,
                "manager_session_id": "boss-d2-batch",
            },
        )
        assert not waited.is_error, waited.content


def _setup_d2_two_account_specialist_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    seat_access: str = "write",
    include_legacy_bot: bool = False,
) -> tuple[Path, Path, Path]:
    """Configure a specialist with a two-candidate seat (clean-1/sonnet -> clean-2/haiku)."""
    trace_file = _install_fake_claude(tmp_path, monkeypatch)
    orig_1 = tmp_path / "orig-1"
    orig_2 = tmp_path / "orig-2"
    clean_1 = tmp_path / "clean-1"
    clean_2 = tmp_path / "clean-2"
    for p in (orig_1, orig_2, clean_1, clean_2):
        p.mkdir(parents=True, exist_ok=True)

    bots: list[dict[str, Any]] = [
        {"id": "video", "name": "视频专家", "description": "剪辑视频"},
    ]
    if include_legacy_bot:
        bots.append(
            {
                "id": "legacy-video",
                "name": "旧视频专家",
                "description": "旧绑定视频处理",
                "provider": "claude",
                "account": "clean-1",
                "model": "sonnet",
            }
        )

    data_dir, work_dir = _setup_data_env(
        tmp_path,
        monkeypatch,
        host=Host(name="codex", source="env"),
        bots=bots,
        seats=[
            {
                "id": "w-seat",
                "kind": "custom",
                "role": "执行" if seat_access == "write" else "只读排查",
                "description": "通用任务",
                "access": seat_access,
                "difficulty": "easy",
                "provider": "claude",
                "account": "clean-1",
                "model": "sonnet",
                "fallbacks": [
                    {"provider": "claude", "account": "clean-2", "model": "haiku"},
                ],
            },
            {
                "id": "other-seat",
                "kind": "custom",
                "role": "备选工位",
                "description": "另一工位",
                "access": seat_access,
                "difficulty": "hard",
                "provider": "claude",
                "account": "clean-2",
                "model": "opus",
            },
        ],
        orchestration_preset="decision",
        accounts=[
            {
                "id": "orig-1",
                "provider": "claude",
                "label": "Orig 1",
                "dir": str(orig_1),
                "managed": True,
                "shares": None,
            },
            {
                "id": "orig-2",
                "provider": "claude",
                "label": "Orig 2",
                "dir": str(orig_2),
                "managed": True,
                "shares": None,
            },
            {
                "id": "clean-1",
                "provider": "claude",
                "label": "Clean 1",
                "dir": str(clean_1),
                "managed": True,
                "kind": "clean",
                "shares": "orig-1",
            },
            {
                "id": "clean-2",
                "provider": "claude",
                "label": "Clean 2",
                "dir": str(clean_2),
                "managed": True,
                "kind": "clean",
                "shares": "orig-2",
            },
        ],
    )
    (data_dir / "settings.json").write_text(
        json.dumps({"version": 1, "max_running": 8, "account_concurrency": {"claude": 1}}),
        encoding="utf-8",
    )
    return data_dir, work_dir, trace_file


@pytest.mark.asyncio
async def test_single_task_auto_specialist_falls_back_when_candidate_fills_or_cools_during_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-2 gap 1: single-task auto-hit and pointed auto-seat fall back on same seat without
    re-running decision or misreporting recommend_seat."""
    from agentnave import account_limits, provider_health

    data_dir, work_dir, trace_file = _setup_d2_two_account_specialist_env(
        tmp_path, monkeypatch, seat_access="read"
    )
    held_claims: list[account_limits.AccountSlotClaim] = []
    stage = {"mode": "fill_primary"}

    def choose_video(_key: str, q: Choice) -> ChoiceAnswer:
        assert "bot:video" in q.options
        if stage["mode"] == "fill_primary":
            held_claims.append(account_limits.acquire_slot("claude", "clean-1"))

        elif stage["mode"] == "fill_all":
            held_claims.append(account_limits.acquire_slot("claude", "clean-1"))
            held_claims.append(account_limits.acquire_slot("claude", "clean-2"))
        return ChoiceAnswer(choice="bot:video")

    def cool_primary() -> None:
        assert stage["mode"] == "cool_primary"
        provider_health.record(data_dir, "claude", "quota", "sonnet", account="clean-1")

    fake_client = _FakeDecisionClient(choose_video, on_score_only=cool_primary)
    _patch_decision_client(monkeypatch, fake_client)

    try:
        async with Client(mcp) as client:
            # 1) Single-task auto-hit (seat="auto", bot omitted): primary fills during decision.
            res1 = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"prompt": "剪辑视频 1", "seat": "auto", "access": "read"}],
                    "cwd": str(work_dir),
                    "manager_session_id": "boss-d2-single-1",
                },
            )
            assert not res1.is_error, res1.content
            p1 = _payload(res1.structured_content)
            assert p1["bot"] == "video"
            assert p1["seat"] == "w-seat"
            assert p1["account"] == "clean-2"
            assert p1["model"] == "haiku"
            assert p1.get("seat_fallback") is not None
            rec1 = _payload(p1["recommendation"])
            assert rec1["account"] == "clean-2"
            assert rec1["model"] == "haiku"
            assert len(fake_client.requests) == 1
            await client.call_tool(
                "wait",
                {
                    "ids": [p1["invocation_id"]],
                    "wait_seconds": 270,
                    "manager_session_id": "boss-d2-single-1",
                },
            )
            while held_claims:
                held_claims.pop().release()

            # 2) Single-task pointed bot + seat="auto": primary enters cooldown during decision.
            stage["mode"] = "cool_primary"
            res2 = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {"bot": "video", "prompt": "剪辑视频 2", "seat": "auto", "access": "read"}
                    ],
                    "cwd": str(work_dir),
                    "manager_session_id": "boss-d2-single-2",
                },
            )
            assert not res2.is_error, res2.content
            p2 = _payload(res2.structured_content)
            assert p2["bot"] == "video"
            assert p2["seat"] == "w-seat"
            assert p2["account"] == "clean-2"
            assert p2["model"] == "haiku"
            assert p2.get("seat_fallback") is not None
            rec2 = _payload(p2["recommendation"])
            assert rec2["account"] == "clean-2"
            assert rec2["model"] == "haiku"
            assert len(fake_client.requests) == 2
            await client.call_tool(
                "wait",
                {
                    "ids": [p2["invocation_id"]],
                    "wait_seconds": 270,
                    "manager_session_id": "boss-d2-single-2",
                },
            )

            # 3) Exhausted: both candidates unavailable during decision -> clean error, no recommend_seat hint.
            provider_health.clear(data_dir, "claude")
            stage["mode"] = "fill_all"
            res3 = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"prompt": "剪辑视频 3", "seat": "auto", "access": "read"}],
                    "cwd": str(work_dir),
                    "manager_session_id": "boss-d2-single-3",
                },
            )
            assert res3.is_error
            assert "w-seat" in str(res3.content)
            assert "recommend_seat" not in str(res3.content)
            assert len(fake_client.requests) == 3

        traces = _read_traces(trace_file)
        assert len(traces) == 2
        assert all(Path(t["config_dir"]).name == "clean-2" for t in traces)
    finally:
        while held_claims:
            held_claims.pop().release()


@pytest.mark.asyncio
async def test_specialist_weighted_draw_keeps_the_one_slot_limit_and_draws_again_on_a_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """start_bot on a random seat: a full clean account is left out of the draw, and one that
    fills between the snapshot and its slot sends the specialist to the seat's other candidate."""
    from agentnave import account_limits, seat_fallbacks

    data_dir, work_dir, _trace_file = _setup_d2_two_account_specialist_env(
        tmp_path, monkeypatch, seat_access="read"
    )
    seats_doc = json.loads((data_dir / "seats.json").read_text(encoding="utf-8"))
    seats_doc["random_candidates"] = True
    seats_doc["seats"][0]["weight"] = 9
    (data_dir / "seats.json").write_text(json.dumps(seats_doc), encoding="utf-8")
    totals: list[int] = []

    def heaviest_first(total: int) -> int:
        totals.append(total)
        return 0

    monkeypatch.setattr(seat_fallbacks, "draw_below", heaviest_first)

    async def start(session: str) -> dict[str, Any]:
        result = await client.call_tool(
            "start_bot",
            {
                "bot": "video",
                "seat": "w-seat",
                "prompt": "剪辑",
                "cwd": str(work_dir),
                "access": "read",
                "manager_session_id": session,
            },
        )
        assert not result.is_error, result.content
        payload = _payload(result.structured_content)
        await client.call_tool(
            "wait",
            {
                "ids": [payload["invocation_id"]],
                "wait_seconds": 270,
                "manager_session_id": session,
            },
        )
        return payload

    held = account_limits.acquire_slot("claude", "clean-1")
    try:
        async with Client(mcp) as client:
            # clean-1 is already full in the snapshot: one candidate is left, nothing is drawn.
            first = await start("boss-weighted-1")
            assert (first["account"], first["model"]) == ("clean-2", "haiku")
            assert totals == []

            # The snapshot misses the full slot: the draw takes clean-1, its slot refuses, and
            # the specialist chooses again from a fresh snapshot.
            real_full = account_limits.full_accounts

            def racing_full(candidates: Any) -> dict[tuple[str, str | None], int]:
                return {} if not totals else real_full(candidates)

            monkeypatch.setattr(account_limits, "full_accounts", racing_full)
            second = await start("boss-weighted-2")
            assert (second["account"], second["model"]) == ("clean-2", "haiku")
            assert totals == [10]
    finally:
        held.release()


@pytest.mark.asyncio
async def test_specialist_capacity_race_between_verify_and_acquire_slot_reselects_without_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-2 gap 2: concurrent AccountCapacityError after verify_bot_pinned_target reselects on
    same seat via with_reselection for both single and batch, with zero leaked channels/leases
    and exact launch count."""
    from agentnave import account_limits
    from agentnave import conversations as conversations_mod

    _data_dir, work_dir, trace_file = _setup_d2_two_account_specialist_env(
        tmp_path, monkeypatch, seat_access="write"
    )
    # Initialize git repo so isolation={} exercises acquire_task_isolation -> check_account too.
    subprocess.run(["git", "init", "-q"], cwd=work_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=work_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=work_dir, check=True)
    (work_dir / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=work_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=work_dir, check=True)

    def choose_video(_key: str, q: Choice) -> ChoiceAnswer:
        pick = next(opt for opt in q.options if opt == "bot:video")
        race_armed["armed"] = True
        return ChoiceAnswer(choice=pick)

    fake_client = _FakeDecisionClient(choose_video)
    _patch_decision_client(monkeypatch, fake_client)

    real_full_accounts = account_limits.full_accounts
    real_acquire_slot = conversations_mod.acquire_slot
    real_check_account = conversations_mod.check_account
    stolen: list[account_limits.AccountSlotClaim] = []
    capacity_events: list[tuple[str, str, str | None]] = []
    race_armed = {"armed": False}

    def raced_full_accounts(candidates: Any) -> dict[tuple[str, str | None], int]:
        found = real_full_accounts(candidates)
        if race_armed["armed"] and not stolen and ("claude", "clean-1") in list(candidates):
            # Steal clean-1's only slot right after verify_bot_pinned_target's snapshot.
            stolen.append(account_limits.acquire_slot("claude", "clean-1"))
            race_armed["armed"] = False
        return found

    def traced_acquire_slot(provider: str, account: str | None) -> account_limits.AccountSlotClaim:
        try:
            claim = real_acquire_slot(provider, account)
        except account_limits.AccountCapacityError:
            capacity_events.append(("acquire_slot", provider, account))
            raise
        capacity_events.append(("acquired", provider, account))
        return claim

    def traced_check_account(provider: str, account: str | None) -> None:
        try:
            real_check_account(provider, account)
        except account_limits.AccountCapacityError:
            capacity_events.append(("check_account", provider, account))
            raise

    monkeypatch.setattr(account_limits, "full_accounts", raced_full_accounts)
    monkeypatch.setattr(conversations_mod, "acquire_slot", traced_acquire_slot)
    monkeypatch.setattr(conversations_mod, "check_account", traced_check_account)

    try:
        async with Client(mcp) as client:
            # 1) Single task without isolation: races into start_task -> acquire_slot.
            res1 = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"prompt": "剪辑竞态 1", "seat": "auto", "access": "write"}],
                    "cwd": str(work_dir),
                    "manager_session_id": "boss-d2-race-1",
                },
            )
            assert not res1.is_error, res1.content
            p1 = _payload(res1.structured_content)
            assert p1["seat"] == "w-seat"
            assert p1["account"] == "clean-2"
            assert p1["model"] == "haiku"
            assert p1.get("seat_fallback") is not None
            assert ("acquire_slot", "claude", "clean-1") in capacity_events
            assert ("acquired", "claude", "clean-2") in capacity_events
            assert len(fake_client.requests) == 1
            await client.call_tool(
                "wait",
                {
                    "ids": [p1["invocation_id"]],
                    "wait_seconds": 270,
                    "manager_session_id": "boss-d2-race-1",
                },
            )
            while stolen:
                stolen.pop().release()

            # 2) Batch item with isolation={}: races into acquire_task_isolation -> check_account.
            res2 = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "prompt": "剪辑隔离竞态 2",
                            "access": "write",
                            "isolation": {},
                        },
                        {
                            "prompt": "剪辑隔离竞态 3",
                            "access": "write",
                        },
                    ],
                    "cwd": str(work_dir),
                    "manager_session_id": "boss-d2-race-2",
                },
            )
            assert not res2.is_error, res2.content
            batch_items = cast(list[dict[str, Any]], _payload(res2.structured_content)["results"])
            assert batch_items[0]["account"] == "clean-2"
            assert batch_items[0]["model"] == "haiku"
            assert batch_items[0].get("isolation") is not None
            assert batch_items[0].get("seat_fallback") is not None
            # Second item cannot use clean-1 (still stolen) or clean-2 (if still running) or succeeds once clean-2 frees;
            # either way decision model was called only once for the batch (2 total calls).
            assert ("check_account", "claude", "clean-1") in capacity_events
            assert len(fake_client.requests) == 2
            ids_to_wait = [
                item["invocation_id"] for item in batch_items if item.get("invocation_id")
            ]
            if ids_to_wait:
                await client.call_tool(
                    "wait",
                    {
                        "ids": ids_to_wait,
                        "wait_seconds": 270,
                        "manager_session_id": "boss-d2-race-2",
                    },
                )

        traces = _read_traces(trace_file)
        assert len(traces) == 1 + len(ids_to_wait)
        assert all(Path(t["config_dir"]).name == "clean-2" for t in traces)
    finally:
        while stolen:
            stolen.pop().release()


@pytest.mark.asyncio
async def test_pinned_start_bot_and_legacy_binding_never_fallback_on_capacity_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pinned start_bot and legacy bindings never silently fall back."""
    from agentnave import account_limits

    _data_dir, work_dir, trace_file = _setup_d2_two_account_specialist_env(
        tmp_path, monkeypatch, seat_access="read", include_legacy_bot=True
    )
    real_full_accounts = account_limits.full_accounts
    stolen: list[account_limits.AccountSlotClaim] = []
    race_armed = {"armed": True}

    def raced_full_accounts(candidates: Any) -> dict[tuple[str, str | None], int]:
        found = real_full_accounts(candidates)
        if race_armed["armed"] and not stolen and ("claude", "clean-1") in list(candidates):
            stolen.append(account_limits.acquire_slot("claude", "clean-1"))
            race_armed["armed"] = False
        return found

    monkeypatch.setattr(account_limits, "full_accounts", raced_full_accounts)

    try:
        async with Client(mcp) as client:
            # 1) Direct start_bot with pinned recommendation fails on capacity race, never falls back to clean-2.
            pinned_res = await client.call_tool(
                "start_bot",
                {
                    "bot": "video",
                    "seat": "w-seat",
                    "provider": "claude",
                    "account": "clean-1",
                    "model": "sonnet",
                    "prompt": "固定推荐不可切换",
                    "cwd": str(work_dir),
                    "access": "read",
                    "manager_session_id": "boss-d2-neg-1",
                },
            )
            assert pinned_res.is_error
            assert "concurrency limit" in str(pinned_res.content) or "allows 1" in str(
                pinned_res.content
            )
            while stolen:
                stolen.pop().release()

            # 2) Legacy-bound bot without seat fails on capacity race, never switches.
            race_armed["armed"] = True
            legacy_res = await client.call_tool(
                "start_bot",
                {
                    "bot": "legacy-video",
                    "prompt": "旧绑定不可切换",
                    "cwd": str(work_dir),
                    "access": "read",
                    "manager_session_id": "boss-d2-neg-2",
                },
            )
            assert legacy_res.is_error
            assert "concurrency limit" in str(legacy_res.content) or "allows 1" in str(
                legacy_res.content
            )
            while stolen:
                stolen.pop().release()

        assert _read_traces(trace_file) == []
    finally:
        while stolen:
            stolen.pop().release()
