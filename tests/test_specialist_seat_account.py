"""A specialist runs as the account its seat names, the default one included (ADR-0159)."""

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
from agentnave.bot_seats import SpecialistTarget, resolve_bot_execution_target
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
BOT = BotConfig(id="video", name="视频制作师", description="做宣传片")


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


def _resolve(seat: str, data: Path, host: Host | None = None) -> SpecialistTarget:
    return resolve_bot_execution_target(
        BOT, seat=seat, host=host or Host(), excluded=frozenset(), root=data
    )


@pytest.mark.parametrize("provider", PROVIDERS)
def test_every_cli_runs_a_specialist_on_its_default_account(
    provider: ProviderName, data: Path
) -> None:
    _write(data / "seats.json", {"version": 1, "seats": [_seat("s", provider)]})
    # The default account never needs accounts.json, not even a readable one.
    (data / "accounts.json").write_text("{broken", encoding="utf-8")
    target = _resolve("s", data)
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
    _write(
        data / "seats.json",
        {
            "version": 1,
            "seats": [
                _seat("named", "claude", account="work"),
                _seat("agy-clean", "antigravity", account="agy"),
                _seat("agy-default", "antigravity"),
            ],
        },
    )
    named = _resolve("named", data)
    assert (named.account, named.account_kind) == ("work", None)

    monkeypatch.setattr(bot_seats.sys, "platform", "win32")
    with pytest.raises(ValueError, match="unsupported on Windows"):
        _resolve("agy-clean", data)
    assert _resolve("agy-default", data).account is None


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
    assert "人设不授予额外权限" in persona
    assert "剪辑师" not in materials
    # Stated for every specialist, not only for one with skills.
    assert "如实报告缺什么" in materials


def test_receipt_follows_the_account_that_really_started() -> None:
    found = Recommendation(
        "s",
        "s",
        None,
        False,
        False,
        [Candidate("s", "s", provider="claude", account="c1", bot="video", account_kind="clean")],
        provider="claude",
        account="c1",
        model="m1",
        bot="video",
        account_kind="clean",
    )
    started = cast(TaskStartPayload, {"status": "running", "reason": "started", "provider": "grok"})
    payload = recommendation_payload(found, started)
    for receipt in (payload, payload["candidates"][0]):
        assert receipt.get("provider") == "grok"
        assert "account" not in receipt and "account_kind" not in receipt
    assert recommendation_payload(found).get("account_kind") == "clean"


@pytest.mark.asyncio
async def test_default_account_thread_starts_resumes_and_keeps_its_home(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Started on the host's own default account, resumed without a seat, never moved elsewhere."""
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
            f'@"{sys.executable}" "%~dp0claude.py" %*\n', encoding="utf-8"
        )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env", "claude"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    work = tmp_path / "work"
    work.mkdir()
    home = tmp_path / ".agentnave-bots" / "video"
    home.mkdir(parents=True)
    (home / "PERSONA.md").write_text("VIDEO_PERSONA", encoding="utf-8")
    _write(
        data / "bots.json",
        {
            "version": 3,
            "root": str(home.parent),
            "bots": [{"id": "video", "name": "视频制作师", "description": "做宣传片"}],
        },
    )
    clean = {"id": "c1", "provider": "claude", "label": "干净", "dir": str(tmp_path / "c1")}
    _write(
        data / "accounts.json",
        {"version": 1, "accounts": [{**clean, "managed": True, "kind": "clean"}]},
    )
    _write(
        data / "seats.json",
        {
            "version": 1,
            "seats": [_seat("plain", "claude"), _seat("isolated", "claude", account="c1")],
        },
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

    first = await call(seat="plain", cwd=str(work), provider="claude", model="m1")
    assert not first.is_error, first.content
    started = cast(dict[str, Any], first.structured_content)
    assert "account" not in started and "account_kind" not in started

    resumed = await call(session_id="sess-default")
    assert not resumed.is_error, resumed.content
    runs = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert [run["home"] for run in runs] == [None, None]
    assert "VIDEO_PERSONA" in runs[0]["prompt"].split(TASK_SEPARATOR, 1)[0]
    assert any("sess-default" in arg for arg in runs[1]["argv"])

    moved = await call(session_id="sess-default", seat="isolated")
    assert moved.is_error
    assert "cannot be resumed" in str(moved.content)
    stale = await call(seat="isolated", cwd=str(work), provider="claude", model="m1")
    assert stale.is_error
    assert "not default account" in str(stale.content)
