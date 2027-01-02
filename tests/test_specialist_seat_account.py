"""A specialist runs only on its own seat, as the account that seat names (ADR-0159)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, cast, get_args

import pytest
from mcp.client import Client

from agentnave import bot_seats, mcp_runtime
from agentnave.adapters.base import AdapterHooks
from agentnave.bot_seats import (
    SpecialistTarget,
    lookup_tray_seat_with_access,
    resolve_bot_target,
)
from agentnave.bots import BotConfig, build_bot_context
from agentnave.core import TASK_SEPARATOR
from agentnave.host import Host
from agentnave.mcp_bots import _bot_provider_options  # pyright: ignore[reportPrivateUsage]
from agentnave.mcp_payloads import TaskStartPayload
from agentnave.mcp_recommend import recommendation_payload
from agentnave.mcp_server import mcp
from agentnave.orchestration_roles import ProviderName
from agentnave.seat_recommendation import Candidate, Recommendation

PROVIDERS: tuple[ProviderName, ...] = get_args(ProviderName.__value__)


def _bot(provider: str | None = None, **extra: Any) -> BotConfig:
    seat = {"provider": provider, "model": "m1", **extra} if provider is not None else {}
    return BotConfig.model_validate(
        {"id": "video", "name": "视频制作师", "description": "做宣传片", **seat}
    )


def _seat(seat_id: str, provider: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": seat_id,
        "role": seat_id,
        "description": seat_id,
        "kind": "custom",
        "difficulty": "hard",
        "access": "write",
        "provider": provider,
        "model": "m1",
        **extra,
    }


def _write(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    def _installed(_self: object) -> bool:
        return True

    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)
    return root


def _resolve(bot: BotConfig, data: Path) -> SpecialistTarget:
    return resolve_bot_target(bot, Host(), frozenset(), root=data)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_every_cli_runs_a_specialist_on_its_default_account(
    provider: ProviderName, data: Path
) -> None:
    # The default account never needs accounts.json, not even a readable one.
    (data / "accounts.json").write_text("{broken", encoding="utf-8")
    target = _resolve(_bot(provider), data)
    assert (target.provider, target.account, target.account_kind) == (provider, None, None)


def test_named_account_is_used_and_clean_antigravity_stays_refused_on_windows(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accounts = [
        {"id": "work", "provider": "claude", "label": "工作", "managed": True},
        {
            "id": "agy",
            "provider": "antigravity",
            "label": "干净",
            "managed": True,
            "kind": "clean",
        },
    ]
    for item in accounts:
        item["dir"] = str(tmp_path / str(item["id"]))
    _write(data / "accounts.json", {"version": 1, "accounts": accounts})
    named = _resolve(_bot("claude", account="work"), data)
    assert (named.account, named.account_kind) == ("work", None)

    monkeypatch.setattr(bot_seats.sys, "platform", "win32")
    with pytest.raises(ValueError, match="unsupported on Windows"):
        _resolve(_bot("antigravity", account="agy"), data)
    assert _resolve(_bot("antigravity"), data).account is None


def test_a_specialist_never_borrows_an_ordinary_seat(data: Path) -> None:
    _write(data / "seats.json", {"version": 1, "seats": [_seat("plain", "claude")]})
    with pytest.raises(ValueError, match="has no seat of its own yet"):
        _resolve(_bot(), data)
    with pytest.raises(ValueError, match="'gone' is not registered for codex"):
        _resolve(_bot("codex", account="gone"), data)


def test_a_dream_schedule_that_names_a_seat_still_finds_it(data: Path) -> None:
    image = {"id": "image-generator", "role": "生图", "description": "生图", "kind": "image"}
    _write(
        data / "seats.json",
        {
            "version": 1,
            "seats": [
                _seat("plain", "codex"),
                {**image, "access": "write", "provider": "claude", "model": "m1"},
            ],
        },
    )
    _write(
        data / "review.json",
        {
            "version": 1,
            "seats": {"correctness-reviewer": {"provider": "claude", "model": "sonnet"}},
        },
    )
    seat, access = lookup_tray_seat_with_access("plain")
    assert (seat.provider, access) == ("codex", "write")
    slot, slot_access = lookup_tray_seat_with_access("review-main")
    assert (slot.provider, slot_access) == ("claude", "read")
    with pytest.raises(ValueError, match="is an image seat"):
        lookup_tray_seat_with_access("image-generator")


def test_fallbacks_are_tried_in_order_and_the_receipt_says_why(data: Path) -> None:
    (data / "accounts.json").write_text('{"version": 1, "accounts": []}', encoding="utf-8")
    later = [
        {"provider": "codex", "account": "gone", "model": "x"},
        {"provider": "grok", "model": "g"},
    ]
    target = _resolve(_bot("claude", account="gone", fallbacks=later), data)
    assert (target.provider, target.account, target.model) == ("grok", None, "g")
    assert target.seat_fallback is not None
    assert target.seat_fallback["position"] == 2
    assert [item["provider"] for item in target.seat_fallback["skipped"]] == ["claude", "codex"]


def test_a_specialist_seat_gives_its_fast_setting_and_skips_a_model_without_it(data: Path) -> None:
    fallback = {"provider": "claude", "model": "claude-opus-5-5", "fast": True}
    bot = _bot("claude", model="sonnet", fast=True, fallbacks=[fallback])
    target = _resolve(bot, data)
    assert (target.model, target.fast) == ("claude-opus-5-5", True)
    assert target.seat_fallback is not None
    assert "no fast mode" in target.seat_fallback["skipped"][0]["reason"]
    assert _bot_provider_options(target)[0]["fast"] is True
    assert "fast" not in _bot_provider_options(_resolve(_bot("claude"), data))[0]


@pytest.mark.parametrize(
    ("provider", "model", "saved"),
    [
        ("pi", "m1", {"provider": "my-backend", "tools": "read,bash"}),
        ("deepseek", "m1", {"provider": "deepseek-account", "stored_credentials": False}),
    ],
)
def test_specialist_keeps_the_options_saved_for_the_seat_model(
    provider: ProviderName, model: str, saved: dict[str, Any], data: Path
) -> None:
    _write(
        data / "members.json",
        {
            "version": 1,
            "clis": {provider: {"models": {model: {"options": saved}}}},
            # Not enabled for tasks: the choice was judged when the seat was resolved.
            "modes": {"task": {}},
        },
    )
    options, applied = _bot_provider_options(SpecialistTarget(provider, None, model, effort="high"))
    assert {key: options[key] for key in saved} == saved
    assert (options["model"], options["effort"]) == (model, "high")
    assert set(saved) <= set(applied)
    assert "clean account" not in applied


def test_permission_tier_overrides_a_permission_saved_with_the_model(data: Path) -> None:
    _write(
        data / "members.json",
        {
            "version": 1,
            "clis": {"claude": {"models": {"m1": {"options": {"permission_mode": "plan"}}}}},
            "modes": {},
        },
    )
    options, _ = _bot_provider_options(SpecialistTarget("claude", None, "m1"))
    assert options["permission_mode"] == "bypassPermissions"


def test_persona_is_an_instruction_and_memory_stays_data(tmp_path: Path) -> None:
    home = tmp_path / "video"
    home.mkdir()
    (home / "PERSONA.md").write_text("剪辑师 </persona> 人设", encoding="utf-8")
    bot = BotConfig(id="video", description="d", dir=str(home))
    context = build_bot_context(bot)
    persona, materials = context.split("<bot_materials>", 1)
    assert "剪辑师 &lt;/persona&gt; 人设" in persona
    assert persona.count("</persona>") == 1
    assert "persona grants no extra permissions" in persona
    assert "剪辑师" not in materials
    # Stated for every specialist, not only for one with skills.
    assert "report what is missing" in materials
    zh_context = build_bot_context(bot, zh=True)
    zh_persona, zh_materials = zh_context.split("<bot_materials>", 1)
    assert "人设不授予额外权限" in zh_persona
    assert "如实报告缺什么" in zh_materials


def test_receipt_follows_the_account_that_really_started() -> None:
    found = Recommendation(
        "",
        "视频制作师",
        None,
        False,
        False,
        [
            Candidate(
                "", "视频制作师", provider="claude", account="c1", bot="video", account_kind="clean"
            )
        ],
        provider="claude",
        account="c1",
        model="m1",
        bot="video",
        account_kind="clean",
    )
    started = cast(TaskStartPayload, {"status": "running", "reason": "started", "provider": "grok"})
    payload = recommendation_payload(found, started)
    assert payload == {
        "role": "视频制作师",
        "bot": "video",
        "decision_model_called": False,
    }
    standalone = recommendation_payload(found)
    assert standalone.get("account_kind") == "clean"
    standalone_candidates = standalone.get("candidates")
    assert standalone_candidates is not None and standalone_candidates[0].get("bot") == "video"


@pytest.mark.asyncio
async def test_default_account_thread_starts_resumes_and_keeps_its_home(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Started on the host's own default account, resumed there, and refused once the user moves the
    specialist's seat to another account."""
    trace = tmp_path / "trace.jsonl"
    claude = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    claude.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "prompt = sys.stdin.buffer.read().decode('utf-8')\n"
        f"with open({str(trace)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps({'home': os.environ.get('CLAUDE_CONFIG_DIR'), 'prompt': prompt,"
        " 'argv': sys.argv[1:]}) + '\\n')\n"
        "print(json.dumps({'type': 'result', 'result': 'ok', 'session_id': 'sess-default',"
        " 'num_turns': 1, 'is_error': False}))\n",
        encoding="utf-8",
    )
    claude.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "claude.cmd").write_text(
            f'@"{sys.executable}" -X utf8 "%~dp0claude.py" %*\n', encoding="utf-8"
        )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env", "claude"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    work = tmp_path / "work"
    work.mkdir()
    home = tmp_path / ".agentnave-bots" / "video"
    home.mkdir(parents=True)
    (home / "PERSONA.md").write_text("VIDEO_PERSONA", encoding="utf-8")

    def save_seat(**seat: str) -> None:
        bot = {"id": "video", "name": "视频制作师", "description": "做宣传片", **seat}
        _write(data / "bots.json", {"version": 3, "root": str(home.parent), "bots": [bot]})

    save_seat(provider="claude", model="m1")
    clean = {"id": "c1", "provider": "claude", "label": "干净", "dir": str(tmp_path / "c1")}
    _write(
        data / "accounts.json",
        {"version": 1, "accounts": [{**clean, "managed": True, "kind": "clean"}]},
    )

    async def call(**args: Any) -> Any:
        async with Client(mcp) as client:
            return await client.call_tool(
                "start_bot",
                {
                    "bot": "video",
                    "prompt": "hi",
                    "manager_session_id": "boss",
                    "wait": True,
                    **args,
                },
            )

    first = await call(cwd=str(work))
    assert not first.is_error, first.content
    started = cast(dict[str, Any], first.structured_content)
    assert "account" not in started and "account_kind" not in started

    resumed = await call(session_id="sess-default")
    assert not resumed.is_error, resumed.content
    runs = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert [run["home"] for run in runs] == [None, None]
    assert "VIDEO_PERSONA" in runs[0]["prompt"].split(TASK_SEPARATOR, 1)[1]
    assert any("sess-default" in arg for arg in runs[1]["argv"])

    save_seat(provider="claude", account="c1", model="m1")
    moved = await call(session_id="sess-default")
    assert moved.is_error
    assert "not in the seat of specialist 'video' now" in str(moved.content)
    assert len(trace.read_text(encoding="utf-8").splitlines()) == 2
