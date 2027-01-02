from __future__ import annotations

import asyncio
import functools
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from conftest import write_group_seats
from dispatch_args import dispatch_args
from fake_cli import CLAUDE_OVER_PRINT, CLAUDE_SESSION, write_fake_cli
from jsonschema import Draft202012Validator
from mcp import Client, StdioServerParameters
from mcp.server import MCPServer
from mcp_types import CallToolResult, TextContent

from agentnave import (
    __version__,
    decision_engine,
    mcp_runtime,
    mcp_server,
    seat_recommendation,
    wait_guidance,
)
from agentnave.adapters.base import AdapterHooks
from agentnave.core import TASK_SEPARATOR
from agentnave.decision_model import (
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
    ScoreAnswer,
)
from agentnave.host import Host, HostName
from agentnave.mcp_projection import without_empty_fields
from agentnave.mcp_server import mcp
from agentnave.orchestration_roles import role_catalog
from agentnave.processes import spawn_process, terminate_process_tree


def _native_seat_guidance(host: Host, model: str | None, effort: str | None) -> str:
    return mcp_runtime.native_seat_dispatch(host, model, effort)[1]


EXPECTED_TOOLS = [
    "start_agent",
    "wait",
    "answer_prompt",
    "cancel",
    "list",
    "list_members",
    "set_provider_cooldown",
    "clear_provider_cooldown",
    "run_round",
    "decide_answers",
    "handoff",
    "read_conversation",
    "isolated_dirs",
    "send_to_agent",
]


@pytest.fixture(autouse=True)
def host_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentnave.host import Host

    def installed(_adapter: AdapterHooks) -> bool:
        return True

    monkeypatch.delenv("AGENTNAVE_HOST", raising=False)
    monkeypatch.delenv("AGENTNAVE_EXCLUDED_PROVIDERS", raising=False)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", installed)


def _server_args(module: str) -> list[str]:
    # The server runs in its own process, outside the suite's print-only Claude fixture.
    return [
        "-c",
        CLAUDE_OVER_PRINT + "import os; os.environ.setdefault('AGENTNAVE_HOST', 'hermes'); "
        f"import {module} as server; "
        "server.main()",
    ]


def _install_fake_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, fixed_session: bool = False
) -> None:
    session_setup = "session = 'session-e2e'\n" if fixed_session else CLAUDE_SESSION
    script = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys, time\n"
        f"{session_setup}"
        # Windows decodes text stdin with the locale's code page, not the UTF-8 sent.
        "prompt = sys.stdin.buffer.read().decode()\n"
        f"assert not prompt.startswith({TASK_SEPARATOR!r})\n"
        f"assert {TASK_SEPARATOR!r} in prompt or any(a.startswith('--resume=') for a in sys.argv)\n"
        f"prompt = prompt.split({TASK_SEPARATOR!r}, 1)[0]\n"
        "if prompt == 'finish':\n"
        "    for _ in range(8):\n"
        "        print(json.dumps({'type':'stream_event','event':{'delta':{'type':'text_delta','text':'working '}}}), flush=True)\n"
        "        time.sleep(0.05)\n"
        "if prompt in ('blocker', 'quota blocker') or prompt.endswith('\\nblocker'):\n"
        "    for text in ['旧' * 1100, '新进展']:\n"
        "        print(json.dumps({'type':'stream_event','event':{'delta':{'type':'text_delta','text':text}}}), flush=True)\n"
        "    print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','id':'t1','name':'Bash','input':{'secret':'DO_NOT_RETURN'}}]}}), flush=True)\n"
        "    for _ in range(5):\n"
        "        error = 'insufficient_quota' if prompt == 'quota blocker' else 'authentication_failed'\n"
        "        print(json.dumps({'type':'system','subtype':'api_retry','error':error}), flush=True)\n"
        "        time.sleep(0.05)\n"
        "    time.sleep(30)\n"
        "if prompt.endswith('take a nap'):\n"
        "    print(json.dumps({'type':'stream_event','event':{'delta':{'type':'text_delta','text':'still working'}}}), flush=True)\n"
        "    time.sleep(30)\n"
        "if prompt == 'sleep':\n"
        "    time.sleep(30)\n"
        "print(json.dumps({'type': 'result', 'result': prompt.upper(), "
        "'session_id': session, 'num_turns': 1, 'is_error': False}))\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "claude.cmd").write_text(
            f'@"{sys.executable}" -X utf8 "%~dp0claude.py" %*\n', encoding="utf-8"
        )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")


def _payload(value: object) -> dict[str, object]:
    return cast(dict[str, object], value)


_REVIEW_SLOTS = {"review-main", "review-quick", "review-verify"}


def _task_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """The published start_agent task item; definitions are inlined."""
    return schema["properties"]["tasks"]["items"]


def _seat_enums(schema: dict[str, Any]) -> list[set[str]]:
    seat = _task_schema(schema)["properties"]["seat"]
    return [set(choice["enum"]) for choice in seat.get("anyOf", [seat]) if "enum" in choice]


def _first(result: object, key: str = "updates") -> dict[str, object]:
    """The first task update (or round) of a wait result."""
    content = _payload(cast(CallToolResult, result).structured_content)
    return cast(list[dict[str, object]], content[key])[0]


async def _start_and_wait(client: Client, **arguments: object) -> dict[str, object]:
    result = await client.call_tool("start_agent", dispatch_args({"prompt": "ok", **arguments}))
    assert not result.is_error, result.content
    payload = _payload(result.structured_content)
    finished = _first(await client.call_tool("wait", {"ids": [payload["invocation_id"]]}))
    assert finished["status"] == "succeeded", finished
    return payload


@pytest.mark.asyncio
async def test_specialist_seats_dispatch_every_difficulty_and_reject_disabled_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    catalog = role_catalog()
    document = {
        "version": 1,
        "preset": "split",
        "enabled_roles": [role.group for role in catalog],
        **{
            role.group: {
                difficulty: {"provider": "claude", "model": f"{role.group}-{difficulty}"}
                for difficulty in ("easy", "medium", "hard")
            }
            for role in catalog
        },
    }
    path = tmp_path / "orchestration.json"
    write_group_seats(path, document)
    async with Client(mcp) as client:
        for role in catalog:
            for difficulty in ("easy", "medium", "hard"):
                result = await _start_and_wait(
                    client, cwd=str(tmp_path), seat=f"{role.seat_prefix}-{difficulty}"
                )
                assert result["provider"] == "claude"
                assert result["model"] == f"{role.group}-{difficulty}"
                assert result["access"] == role.access
                assert "defaults_applied" not in result
        document["enabled_roles"] = []
        write_group_seats(path, document)
        for role in catalog:
            for arguments in (
                {"cwd": str(tmp_path), "seat": f"{role.seat_prefix}-hard"},
                {"cwd": str(tmp_path), "seat": f"{role.seat_prefix}-hard", "provider": "claude"},
                {"session_id": "session-e2e", "seat": f"{role.seat_prefix}-hard"},
            ):
                rejected = await client.call_tool(
                    "start_agent", dispatch_args({"prompt": "ok", **arguments})
                )
                assert rejected.is_error and "not enabled" in str(rejected.content)
                assert "inherited" not in str(rejected.content)
        for arguments in ({}, {"provider": "claude", "cwd": str(tmp_path)}):
            rejected = await client.call_tool(
                "start_agent",
                dispatch_args({"prompt": "ok", "session_id": "session-e2e", **arguments}),
            )
            assert rejected.is_error and "worker-hard seat is not enabled" in str(rejected.content)
            assert "inherited seat" in str(rejected.content)
        # Existing history stays readable and a new duty keeps the existing inheritance rule.
        resumed = await _start_and_wait(client, session_id="session-e2e", role="普通续接")
        assert "access" not in resumed
    assert json.loads((tmp_path / "seats.json").read_text())["enabled_roles"] == []
    path.unlink()
    async with Client(mcp) as client:
        rejected = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "prompt": "ok", "provider": "claude", "seat": "worker-easy"}
                ],
                "cwd": str(tmp_path),
            },
        )
        assert rejected.is_error and "not enabled" in str(rejected.content)


@pytest.mark.asyncio
async def test_role_switches_filter_complete_published_schemas_and_member_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    path = tmp_path / "orchestration.json"
    catalog = role_catalog()
    saved = {"provider": "claude", "model": "saved"}
    document = {
        "version": 1,
        "preset": "split",
        **{role.group: {"easy": saved} for role in catalog},
        # Only a bound medium seat is published.
        "worker": {"easy": saved, "medium": saved},
    }
    async with Client(mcp) as client:
        for enabled in (
            None,
            [],
            ["worker"],
            [role.group for role in catalog],
            [],
        ):
            write_group_seats(path, {**document, "enabled_roles": enabled})
            expected = set(enabled) if enabled is not None else {"explorer", "worker"}
            tools = await client.list_tools(cache_mode="refresh")
            schemas = json.dumps([tool.model_dump(by_alias=True) for tool in tools.tools])
            start = next(tool for tool in tools.tools if tool.name == "start_agent")
            seats = {
                f"{role.seat_prefix}-{difficulty}"
                for role in catalog
                if role.group in expected
                for difficulty in ("easy", "hard")
            } | ({"worker-medium"} if "worker" in expected else set[str]())
            assert _seat_enums(start.input_schema) == [
                *([seats] if seats else []),
                _REVIEW_SLOTS,
            ]
            for tool in tools.tools:
                Draft202012Validator.check_schema(tool.input_schema)
            listed = _payload((await client.call_tool("list_members", {})).structured_content)
            status = _payload(listed["orchestration"])
            for role in catalog:
                assert (role.group in status) is (role.group in expected)
                for difficulty in ("easy", "hard"):
                    assert (f'"{role.seat_prefix}-{difficulty}"' in schemas) is (
                        role.group in expected
                    )
                assert (f'"{role.seat_prefix}-medium"' in schemas) is (
                    role.group in expected and role.group == "worker"
                )
            if "explorer" in expected:
                unbound = await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "prompt": "ok", "seat": "explorer-medium"}],
                        "cwd": str(tmp_path),
                    },
                )
                assert unbound.is_error and "seat='explorer-easy'" in str(unbound.content)
            assert '"image-generator"' not in schemas
            assert '"image_generation"' not in schemas


@pytest.mark.asyncio
async def test_resume_does_not_inherit_a_declared_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    from agentnave.mcp_server import mcp

    async with Client(mcp) as client:
        await _start_and_wait(
            client, provider="claude", cwd=str(tmp_path), role="出计划", access="read"
        )
        resumed = await _start_and_wait(client, session_id="session-e2e")
        assert "access" not in resumed


@pytest.mark.asyncio
async def test_a_seat_does_not_turn_fast_back_on_after_the_user_turned_it_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    seat = {"provider": "claude", "model": "claude-opus-5-5", "fast": True}
    write_group_seats(
        root / "orchestration.json",
        {"version": 1, "preset": "split", "worker": {"easy": seat}},
    )
    async with Client(mcp) as client:
        first = await _start_and_wait(client, cwd=str(tmp_path), seat="worker-easy")
        assert first["fast"] is True
        off = await _start_and_wait(
            client, session_id="session-e2e", provider_options={"fast": False}
        )
        assert off["fast"] is False
        for _ in range(2):
            kept = await _start_and_wait(client, session_id="session-e2e")
            assert kept["fast"] is False
            assert kept["defaults_applied"] == ["fast (session_id history)"]
        on = await _start_and_wait(
            client, session_id="session-e2e", provider_options={"fast": True}
        )
        assert on["fast"] is True
        # With no explicit off, the seat's own switch decides.
        assert (await _start_and_wait(client, session_id="session-e2e"))["fast"] is True


@pytest.mark.asyncio
async def test_fast_shows_in_receipts_and_records_and_a_resume_can_turn_it_on_or_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.db import Database

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    model = {"model": "claude-opus-5-5"}
    async with Client(mcp) as client:

        async def run(**arguments: object) -> dict[str, object]:
            return await _start_and_wait(client, cwd=str(tmp_path), **arguments)

        plain = await run(provider="claude", provider_options=model)
        assert "fast" not in plain
        on = await run(session_id="session-e2e", provider_options={**model, "fast": True})
        assert on["fast"] is True
        # The finished task's row says so too, ahead of the answer it belongs to.
        waited = await client.call_tool("wait", {"detail": "full", "ids": [on["invocation_id"]]})
        assert _first(waited)["fast"] is True
        # A resume that names nothing keeps the thread's model, effort and speed.
        kept = await run(session_id="session-e2e")
        assert kept["fast"] is True
        assert kept["defaults_applied"] == ["fast (session_id history)"]
        off = await run(session_id="session-e2e", provider_options={"fast": False})
        assert off["fast"] is False and off["model"] == "claude-opus-5-5"
        # Another model leaves the old one's speed behind.
        moved = await run(session_id="session-e2e", provider_options={"model": "sonnet"})
        assert "fast" not in moved
        refused = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "prompt": "ok",
                        "provider": "claude",
                        "provider_options": {"model": "sonnet", "fast": True},
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert refused.is_error and "no fast mode" in str(refused.content)
        listed = _payload(
            (await client.call_tool("list_members", {"provider": "claude"})).structured_content
        )
        assert "fast" in str(_payload(listed["provider_details"])["supported_options"])
    database = Database(root)
    try:
        tasks = database.load(str(plain["conversation_id"]))[0].tasks
    finally:
        database.close()
    assert [task.fast for task in tasks] == [None, True, True, False, None]


@pytest.mark.asyncio
async def test_a_fast_seat_shows_dispatches_and_gives_way_when_its_model_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    fast = {"provider": "claude", "model": "claude-opus-5-5", "fast": True}
    stale = {"provider": "claude", "model": "sonnet", "fast": True}
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "worker": {
                "easy": fast,
                "medium": {**stale, "fallbacks": [fast]},
                "hard": {"provider": "claude", "model": "claude-opus-5-5"},
            },
        },
    )
    (root / "review-slots.json").write_text(
        json.dumps({"version": 1, "local": {"review-main": fast, "review-quick": stale}})
    )
    async with Client(mcp) as client:
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        worker = _payload(_payload(listed["orchestration"])["worker"])
        assert _payload(worker["easy"]) == {"candidates": 1, "usable": 1}
        assert _payload(worker["medium"]) == {"candidates": 2, "usable": 1, "fallback_position": 1}
        assert _payload(worker["hard"]) == {"candidates": 1, "usable": 1}
        review = _payload(listed["review"])
        assert _payload(review["review-main"]) == {"candidates": 1, "usable": 1}
        assert "no fast mode" in str(_payload(review["review-quick"])["reason"])
        for seat_id, expect_fast, pos in (
            ("worker-easy", True, 0),
            ("worker-medium", True, 1),
            ("worker-hard", False, 0),
            ("review-main", True, 0),
        ):
            detail = _payload(
                _payload(
                    (await client.call_tool("list_members", {"seat": seat_id})).structured_content
                )["seat"]
            )
            cand = cast(list[dict[str, object]], detail["candidates"])[pos]
            assert (cand.get("fast") is True) is expect_fast

        started = await _start_and_wait(client, cwd=str(tmp_path), seat="worker-easy")
        assert started["fast"] is True and "defaults_applied" not in started
        moved = await _start_and_wait(client, cwd=str(tmp_path), seat="worker-medium")
        assert (moved["model"], moved["fast"]) == ("claude-opus-5-5", True)
        assert "no fast mode" in str(moved["seat_fallback"])
        assert "fast" not in await _start_and_wait(client, cwd=str(tmp_path), seat="worker-hard")
        off = await _start_and_wait(
            client, cwd=str(tmp_path), seat="worker-easy", provider_options={"fast": False}
        )
        assert off["fast"] is False
        refused = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "ok", "seat": "review-quick"}],
                "cwd": str(tmp_path),
            },
        )
        assert refused.is_error and "no fast mode" in str(refused.content)


@pytest.mark.asyncio
async def test_a_meeting_seat_takes_fast_and_refuses_it_like_a_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))

    def meeting(model: str) -> dict[str, object]:
        def seat(name: str, **options: object) -> dict[str, object]:
            return {"id": name, "provider": "claude", "provider_options": options}

        return {
            "title": "提速",
            "cwd": str(tmp_path),
            "isolated": True,
            "members": [seat("a", model=model, fast=True), seat("b", model=model)],
        }

    async with Client(mcp) as client:
        opened = await client.call_tool("run_round", meeting("claude-opus-5-5"))
        assert not opened.is_error, opened.content
        seats = cast(list[dict[str, object]], _payload(opened.structured_content)["members"])
        assert seats[0]["fast"] is True and "fast" not in seats[1]
        refused = await client.call_tool("run_round", meeting("sonnet"))
        assert refused.is_error and "no fast mode" in str(refused.content)


@pytest.mark.asyncio
async def test_a_native_seat_says_its_fast_setting_cannot_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    (root / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "local": {"review-main": {"provider": "claude", "model": "fable", "fast": True}},
            }
        )
    )
    async with Client(mcp) as client:
        receipt = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "prompt": "ok", "seat": "review-main"}],
                        "cwd": str(tmp_path),
                    },
                )
            ).structured_content
        )
    assert receipt["status"] == "not_started" and "fast" not in receipt
    assert "fast" in str(receipt["warnings"])


@pytest.mark.asyncio
async def test_resume_keeps_the_threads_last_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    async with Client(mcp) as client:
        await _start_and_wait(
            client,
            cwd=str(tmp_path),
            provider="claude",
            provider_options={"model": "cheap", "effort": "low"},
        )
        resumed = await _start_and_wait(client, session_id="session-e2e")
        assert (resumed["model"], resumed["effort"]) == ("cheap", "low")
        assert resumed["defaults_applied"] == ["effort (session_id history)"]
        # A role-named seat that supplies no model for this CLI must still keep the thread's.
        root = tmp_path / "data"
        (root / "review.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "seats": {"correctness-reviewer": {"provider": "codex", "model": "elsewhere"}},
                }
            )
        )
        seated = await _start_and_wait(
            client, session_id="session-e2e", role="correctness-reviewer"
        )
        assert (seated["model"], seated["effort"]) == ("cheap", "low")
        assert any("legacy alias" in item for item in cast(list[str], seated["defaults_applied"]))
        # A seat that does supply the model still wins over the thread's history.
        (root / "review.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "seats": {
                        "correctness-reviewer": {"provider": "claude", "model": "seat-model"}
                    },
                }
            )
        )
        chosen = await _start_and_wait(
            client, session_id="session-e2e", role="correctness-reviewer"
        )
        assert chosen["model"] == "seat-model"
        assert "defaults_applied" not in chosen
        switched = await _start_and_wait(
            client, session_id="session-e2e", provider_options={"model": "other"}
        )
        assert switched["model"] == "other" and "effort" not in switched


def _cli_defaults(root: Path, **claude: object) -> None:
    """What the App last read from Claude's own settings."""
    empty: dict[str, object] = {"model": None, "effort": None, "efforts": {}}
    entry = {**empty, **claude}
    (root / "cli-defaults.json").write_text(json.dumps({"version": 1, "clis": {"claude": entry}}))


@pytest.mark.asyncio
async def test_resume_keeps_the_effort_of_a_thread_that_named_no_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    account = {
        "id": "work",
        "provider": "claude",
        "label": "工作",
        "dir": str(tmp_path / "work-home"),
        "managed": True,
    }
    (root / "accounts.json").write_text(json.dumps({"version": 1, "accounts": [account]}))
    write_fake_cli(
        tmp_path,
        "claude",
        "import json, sys\n"
        "sys.stdin.read()\n"
        "print(json.dumps({'type': 'result', 'result': json.dumps(sys.argv[1:]),"
        " 'session_id': 'session-e2e'}))\n",
    )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    opus = {"model": "opus", "effort": "xhigh", "efforts": {"opus": "xhigh"}}
    kept = ["effort (session_id history)"]

    async def run(client: Client, **arguments: object) -> tuple[dict[str, object], list[str]]:
        started = await client.call_tool(
            "start_agent", dispatch_args({"prompt": "ok", **arguments})
        )
        assert not started.is_error, started.content
        receipt = _payload(started.structured_content)
        update = _first(
            await client.call_tool("wait", {"detail": "full", "ids": [receipt["invocation_id"]]})
        )
        return receipt, cast(list[str], json.loads(str(update["output"])))

    async with Client(mcp) as client:
        _cli_defaults(root, **opus)
        first, argv = await run(client, provider="claude", account="work", cwd=str(tmp_path))
        assert first["effort"] == "xhigh" and "model" not in first
        assert "defaults_applied" not in first and "xhigh" in " ".join(argv)
        # The App no longer knows the CLI's default model, nor the level it runs at.
        _cli_defaults(root)
        for _ in range(2):
            resumed, argv = await run(client, session_id="session-e2e")
            assert resumed["effort"] == "xhigh" and "model" not in resumed
            assert resumed["defaults_applied"] == kept
            assert "xhigh" in " ".join(argv) and "--model" not in " ".join(argv)
        explicit, _ = await run(
            client, session_id="session-e2e", provider_options={"effort": "low", "fast": False}
        )
        assert explicit["effort"] == "low" and "defaults_applied" not in explicit
        resumed, _ = await run(client, session_id="session-e2e")
        assert (resumed["effort"], resumed["fast"]) == ("low", False)
        assert resumed["defaults_applied"] == [*kept, "fast (session_id history)"]
        # The levels the App allows for the model the CLI runs still bind a kept one.
        _cli_defaults(root, **opus)
        models = {"opus": {"efforts": ["high", "xhigh"]}, "haiku": {}}
        members = {"version": 1, "clis": {"claude": {"models": models}}, "modes": {}}
        (root / "members.json").write_text(json.dumps(members))
        refused = await client.call_tool(
            "start_agent", dispatch_args({"prompt": "ok", "session_id": "session-e2e"})
        )
        assert refused.is_error and "Effort 'low' is not allowed" in str(refused.content)
        # Another model, picked in the App or by the caller, does not take the old level.
        (root / "members.json").write_text(
            json.dumps({**members, "defaults": {"task": {"claude": "haiku"}}})
        )
        moved, _ = await run(client, session_id="session-e2e")
        assert moved["model"] == "haiku"
        assert not {"effort", "fast", "defaults_applied"} & moved.keys()
        (root / "members.json").unlink()
        await run(
            client, provider="claude", account="work", cwd=str(tmp_path)
        )  # unnamed again, at xhigh
        named, _ = await run(client, session_id="session-e2e", provider_options={"model": "sonnet"})
        assert named["model"] == "sonnet" and "effort" not in named


@pytest.mark.asyncio
async def test_resume_keeps_the_effort_when_the_same_model_is_named_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    kept = ["effort (session_id history)"]

    def write_seat(**seat: object) -> None:
        write_group_seats(
            root / "orchestration.json",
            {
                "version": 1,
                "preset": "split",
                "worker": {"easy": {"provider": "claude", "model": "chosen", **seat}},
            },
        )

    async with Client(mcp) as client:
        _cli_defaults(root, efforts={"chosen": "xhigh"})
        write_seat()
        first = await _start_and_wait(client, cwd=str(tmp_path), seat="worker-easy", role="实现")
        assert (first["model"], first["effort"]) == ("chosen", "xhigh")
        _cli_defaults(root)
        # The seat still names the thread's model, without a level.
        again = await _start_and_wait(client, session_id="session-e2e")
        assert (again["model"], again["effort"]) == ("chosen", "xhigh")
        assert again["defaults_applied"] == kept
        # A level the seat sets now wins.
        write_seat(effort="high")
        seated = await _start_and_wait(client, session_id="session-e2e")
        assert seated["effort"] == "high" and "defaults_applied" not in seated
        # The caller naming the model the thread already runs on moves nothing either.
        write_seat()
        named = await _start_and_wait(
            client, session_id="session-e2e", provider_options={"model": "chosen"}
        )
        assert (named["model"], named["effort"]) == ("chosen", "high")
        assert named["defaults_applied"] == kept


@pytest.mark.asyncio
async def test_start_agent_resume_inherits_persisted_latest_task_and_explicit_values_win(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.db import Database
    from agentnave.store import Record

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root = tmp_path / "data"
    (root).mkdir()
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "worker": {"easy": {"provider": "claude", "model": "chosen", "effort": "high"}},
        },
    )
    async with Client(mcp) as client:
        started = await _start_and_wait(
            client, cwd=str(tmp_path), seat="worker-easy", role="实现参数推断"
        )
    # A fresh service reads the seat from disk rather than retaining start arguments.
    async with Client(mcp) as client:
        inherited = await _start_and_wait(client, session_id="session-e2e")
        assert inherited["conversation_id"] == started["conversation_id"]
        assert "实现参数推断" in str(_payload(inherited["identity"])["handle"])
        assert inherited["provider"] == "claude"
        assert inherited["model"] == "chosen" and inherited["access"] == "write"
        assert "defaults_applied" not in inherited
        alternate = tmp_path / "alternate"
        alternate.mkdir()
        explicit = await _start_and_wait(
            client,
            session_id="session-e2e",
            provider="claude",
            cwd=str(alternate),
            role="只读复核",
            seat="explorer-hard",
            access="read",
        )
        # Explicit identity wins; the unconfigured seat supplies no model, so the thread's stays.
        assert (explicit["model"], explicit["effort"]) == ("chosen", "high")
        assert explicit["defaults_applied"] == ["effort (session_id history)"]
        missing = await client.call_tool(
            "start_agent", dispatch_args({"prompt": "ok", "session_id": "session-e2e"})
        )
        assert (
            missing.is_error
            and "explorer-hard" in str(missing.content)
            and "does not exist" in str(missing.content)
        )
        write_group_seats(
            root / "orchestration.json",
            {
                "version": 1,
                "preset": "split",
                "explorer": {"hard": {"provider": "claude", "model": "chosen", "effort": "high"}},
            },
        )
        latest = await _start_and_wait(client, session_id="session-e2e")
        assert latest["access"] == "read"
        renamed = await _start_and_wait(client, session_id="session-e2e", role="实现参数推断")
        assert "access" not in renamed
        assert renamed["defaults_applied"] == ["effort (session_id history)"]
        await _start_and_wait(
            client, session_id="session-e2e", role="只读复核", seat="explorer-hard"
        )
        kept = await _start_and_wait(client, session_id="session-e2e", role=" 只读复核 ")
        assert kept["access"] == "read"
        saved = Record.read(Database(root), root / "locks", str(started["conversation_id"]))
        assert saved.state.tasks[1].cwd == str(tmp_path)
        assert saved.state.tasks[-1].cwd == str(alternate)
        # The configured seat now supplies the same model and effort.
        assert (latest["model"], latest["effort"]) == ("chosen", "high")
        changed_provider = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"prompt": "ok", "session_id": "session-e2e", "provider": "grok"}],
                "cwd": str(tmp_path),
            },
        )
        assert changed_provider.is_error and "cannot change provider" in str(
            changed_provider.content
        )
        cleared = await _start_and_wait(client, session_id="session-e2e", role="")
        assert "defaults_applied" not in cleared
        assert cleared["access"] == "read"
    record = Record.read(Database(root), root / "locks", str(started["conversation_id"]))
    assert record.state.tasks[-2].role == "只读复核"
    assert record.state.tasks[-2].seat == "explorer-hard"
    assert record.state.tasks[-1].role is None
    assert record.state.tasks[-1].prompt == "ok"


@pytest.mark.asyncio
async def test_start_agent_resume_unknown_ambiguous_and_foreign_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.db import Database
    from agentnave.native_sessions import boss_key
    from agentnave.store import Conversation, Record, TaskRecord

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root = tmp_path / "data"
    async with Client(mcp) as client:
        for arguments in ({}, {"cwd": str(tmp_path)}, {"provider": "claude"}):
            result = await client.call_tool(
                "start_agent",
                dispatch_args(
                    {"prompt": "ok", "session_id": "unknown-native-session", **arguments}
                ),
            )
            assert result.is_error and "pass provider and cwd" in str(result.content)
        # Native sessions created outside this service remain resumable with explicit identity.
        await _start_and_wait(
            client, provider="claude", cwd=str(tmp_path), session_id="external-session"
        )
        for provider, owner in (
            ("grok", "test-chat"),
            ("claude", "test-chat"),
            ("claude", "other-boss"),
        ):
            record = Record.create(
                Database(root),
                root / "locks",
                Conversation(
                    id=f"saved-{provider}-{owner}",
                    title="PRIVATE_TITLE",
                    kind="task",
                    manager_session=boss_key(None, owner),
                    tasks=[
                        TaskRecord(
                            id=f"saved-{provider}-{owner}",
                            provider=provider,
                            model="own-model" if owner == "test-chat" else "PRIVATE_MODEL",
                            cwd="/PRIVATE_CWD",
                            prompt="PRIVATE_PROMPT",
                            role="own-role" if owner == "test-chat" else "PRIVATE_ROLE",
                            session_id="session-e2e",
                            status="succeeded",
                            time="2099-01-01T00:00:00+00:00",
                        )
                    ],
                ),
            )
            record.release()
        ambiguous = await client.call_tool(
            "start_agent", {"tasks": [{"prompt": "ok", "session_id": "session-e2e"}]}
        )
        assert ambiguous.is_error and "multiple providers" in str(ambiguous.content)
        # Explicit provider disambiguates without exposing another boss's saved arguments.
        selected = await _start_and_wait(
            client, provider="claude", cwd=str(tmp_path), session_id="session-e2e"
        )
        assert "PRIVATE_" not in str(selected)
        assert str(cast(dict[str, object], selected["identity"])["handle"]).endswith("·own-role")
        for arguments in (
            {},
            {"provider": "claude"},
            {"provider": "claude", "cwd": str(tmp_path)},
        ):
            foreign = await client.call_tool(
                "start_agent",
                dispatch_args(
                    {
                        "prompt": "ok",
                        "session_id": "session-e2e",
                        "manager_session_id": "third-boss",
                        **arguments,
                    }
                ),
            )
            assert foreign.is_error and "different manager session" in str(foreign.content)
            assert "forward" in str(foreign.content)
            assert "PRIVATE_" not in str(foreign.content)
        # A thread of a retired CLI stays in history but cannot be resumed (ADR-0119).
        Record.create(
            Database(root),
            root / "locks",
            Conversation(
                id="saved-devin",
                title="Old Devin thread",
                kind="task",
                manager_session=boss_key(None, "test-chat"),
                tasks=[
                    TaskRecord(
                        id="saved-devin",
                        provider="devin",
                        model="swe-1.5",
                        cwd=str(tmp_path),
                        prompt="old",
                        session_id="session-devin",
                        status="succeeded",
                        time="2099-01-01T00:00:00+00:00",
                    )
                ],
            ),
        ).release()
        saved = await client.call_tool("read_conversation", {"conversation_id": "saved-devin"})
        assert not saved.is_error and "Old Devin thread" in str(saved.content)
        retired = await client.call_tool(
            "start_agent", {"tasks": [{"prompt": "ok", "session_id": "session-devin"}]}
        )
        assert retired.is_error and "no longer supported" in str(retired.content)
        refused = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "ok", "provider": "devin"}],
                "cwd": str(tmp_path),
            },
        )
        assert refused.is_error


@pytest.mark.asyncio
async def test_start_agent_provider_inference_reports_unusable_seats_and_requires_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.host import Host

    _install_fake_claude(tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    path = tmp_path / "orchestration.json"
    seat = {"provider": "claude", "model": "chosen"}
    async with Client(mcp) as client:
        for arguments, expected in (
            ({}, "Pass provider"),
            ({"role": "ordinary duty"}, "Pass provider"),
            ({"role": "correctness-reviewer"}, "not configured"),
            ({"seat": "worker-easy"}, "not enabled"),
        ):
            result = await client.call_tool(
                "start_agent", dispatch_args({"prompt": "ok", "cwd": str(tmp_path), **arguments})
            )
            assert result.is_error and expected in str(result.content)
        for content, expected in (
            ("broken", "Invalid orchestration.json"),
            (json.dumps({"version": 1, "preset": "off", "worker": {"easy": seat}}), "not enabled"),
            (json.dumps({"version": 1, "preset": "split"}), "not configured"),
        ):
            path.write_text(content)
            result = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "prompt": "ok", "seat": "worker-easy"}],
                    "cwd": str(tmp_path),
                },
            )
            assert result.is_error and expected in str(result.content)
        write_group_seats(path, {"version": 1, "preset": "split", "worker": {"easy": seat}})
        missing_cwd = await client.call_tool(
            "start_agent", {"tasks": [{"role": "check", "prompt": "ok", "seat": "worker-easy"}]}
        )
        assert missing_cwd.is_error and "cwd is required" in str(missing_cwd.content)
        monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
        native = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "prompt": "ok", "seat": "worker-easy"}],
                        "cwd": str(tmp_path),
                    },
                )
            ).structured_content
        )
        # The seat is this host's own CLI: nothing starts, and the receipt names the subagent run.
        assert native["status"] == "not_started" and native["reason"] == "native_seat"
        assert native["seat"] == "worker-easy" and native["provider"] == "claude"
        assert native["model"] == "chosen" and "effort" not in native
        assert native["message"] == _native_seat_guidance(Host("claude", "env"), "chosen", None)
        assert "nothing to wait for" in cast(str, native["next"])
        assert "invocation_id" not in native and "conversation_id" not in native
        assert "error" not in native and "recommendation" not in native
        assert _started_count((await client.call_tool("list", {})).structured_content) == 0


@pytest.mark.asyncio
async def test_image_generator_seat_defaults_access_resume_and_native(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.host import Host

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    path = tmp_path / "orchestration.json"
    seat = {"provider": "claude", "model": "chosen", "effort": "high"}
    document: dict[str, object] = {
        "version": 1,
        "preset": "split",
        "enabled_roles": [],
        "worker": {"easy": seat, "hard": seat},
    }
    write_group_seats(path, document)
    async with Client(mcp) as client:
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert "image_generation" not in _payload(listed["orchestration"])
        catalog = str(await client.list_tools()) + str(client.instructions)
        assert "image-generator" not in catalog and "image_generation" not in catalog
        missing = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "ok", "seat": "image-generator"}],
                "cwd": str(tmp_path),
            },
        )
        assert missing.is_error and "does not exist in seats.json" in str(missing.content)

        document["image_generation"] = seat
        write_group_seats(path, document)
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert _payload(_payload(listed["orchestration"])["image_generation"])[
            "image-generator"
        ] == {
            "role": "生图",
            "description": "生成图片",
            "candidates": 1,
            "usable": 1,
        }
        img_detail = _payload(
            _payload(
                (
                    await client.call_tool("list_members", {"seat": "image-generator"})
                ).structured_content
            )["seat"]
        )
        assert img_detail["candidates"] == [{"position": 0, **seat, "available": True}]
        assert "worker" not in _payload(listed["orchestration"])
        assert "worker-easy" not in str(await client.list_tools())
        assert "image-generator" in str(await client.list_tools())
        started = await _start_and_wait(
            client, cwd=str(tmp_path), seat="image-generator", role="生成插图"
        )
        assert started["provider"] == "claude" and started["model"] == "chosen"
        assert started["effort"] == "high" and started["access"] == "write"
        assert "defaults_applied" not in started
        resumed = await _start_and_wait(client, session_id="session-e2e")
        assert resumed["conversation_id"] == started["conversation_id"]
        assert resumed["model"] == "chosen" and resumed["access"] == "write"
        assert "defaults_applied" not in resumed
        explicit = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            seat="image-generator",
            provider="claude",
            provider_options={"model": "explicit", "effort": "medium"},
            access="write",
        )
        assert explicit["model"] == "explicit" and explicit["effort"] == "medium"
        assert "defaults_applied" not in explicit
        other_model = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            seat="image-generator",
            provider_options={"model": "explicit"},
        )
        assert other_model["model"] == "explicit" and "effort" not in other_model
        rejected = await client.call_tool(
            "start_agent",
            dispatch_args(
                {"prompt": "ok", "cwd": str(tmp_path), "seat": "image-generator", "access": "read"}
            ),
        )
        assert rejected.is_error and "requires access='write'" in str(rejected.content)

        document["image_generation"] = {"provider": "codex", "model": "other-cli"}
        write_group_seats(path, document)
        replacement = await _start_and_wait(
            client, cwd=str(tmp_path), seat="image-generator", provider="claude"
        )
        assert "model" not in replacement and replacement["access"] == "write"
        assert "defaults_applied" not in replacement

        document["image_generation"] = seat
        document["preset"] = "off"
        write_group_seats(path, document)
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert listed["orchestration"] == {"enabled": False, "picker": "boss"}
        assert "image-generator" not in str(await client.list_tools())
        disabled = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "ok", "seat": "image-generator"}],
                "cwd": str(tmp_path),
            },
        )
        assert disabled.is_error and "not enabled" in str(disabled.content)
        bypass = await _start_and_wait(
            client, cwd=str(tmp_path), seat="image-generator", provider="claude"
        )
        assert "model" not in bypass and "effort" not in bypass

        document["preset"] = "split"
        write_group_seats(path, document)
        monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
        monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert "image_generation" not in _payload(listed["orchestration"])
        assert "image-generator" not in str(await client.list_tools())
        native = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "ok", "seat": "image-generator"}],
                "cwd": str(tmp_path),
            },
        )
        assert native.is_error and "not configured" in str(native.content)


@pytest.mark.asyncio
async def test_mcp_blocker_interrupts_default_wait_with_bounded_public_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    # Later dispatches must use a healthy CLI once Claude reports an auth blocker. CodeBuddy
    # reads one stream-json user frame and keeps stdin open after its result.
    write_fake_cli(
        tmp_path,
        "codebuddy",
        "import json, sys\n"
        "json.loads(sys.stdin.readline())\n"
        "print(json.dumps({'type': 'result', 'result': 'OK', 'session_id': 'cb', "
        "'is_error': False}), flush=True)\n"
        "sys.stdin.read()\n",
    )
    async with Client(mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "blocker"}],
                "cwd": str(tmp_path),
            },
        )
        receipt = _payload(started.structured_content)
        assert receipt["supports_steer"] is False
        invocation_id = receipt["invocation_id"]
        # A later dispatch lists the blocker without taking it from wait.
        blocked = {"id": invocation_id, "kind": "task", "status": "execution_blocked"}
        async with asyncio.timeout(10):
            while True:
                other_result = await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "provider": "codebuddy", "prompt": "hi"}],
                        "cwd": str(tmp_path),
                    },
                )
                assert not other_result.is_error, other_result.content
                other = _payload(other_result.structured_content)
                listed = cast(list[dict[str, object]], other.get("unreceived", []))
                if any(blocked.items() <= item.items() for item in listed):
                    break
                await client.call_tool("wait", {"ids": [other["invocation_id"]]})
        async with asyncio.timeout(3):
            response = await client.call_tool("wait", {"ids": [invocation_id]})
        assert _payload(response.structured_content)["reason"] == "ready"
        assert _payload(response.structured_content)["pending_ids"] == [invocation_id]
        assert _payload(response.structured_content)["all_finished"] is False
        payload = _first(response)
        assert payload["status"] == "running"
        assert payload["reason"] == "execution_blocked"
        assert payload["supports_steer"] is False
        assert _payload(payload["error"])["code"] == "authentication_failed"
        assert "output" not in payload and "output_age_ms" not in payload
        assert "kind" in _payload(payload["activity"])
        assert "DO_NOT_RETURN" not in str(payload)
        assert "provider_usage" not in payload
        peek = _first(await client.call_tool("wait", {"ids": [invocation_id], "wait_seconds": 0}))
        assert peek["progress_heads"] == ["旧" * 200]
        assert "output" not in peek
        assert "DO_NOT_RETURN" not in str(peek)
        hidden = _first(
            await client.call_tool(
                "wait", {"ids": [invocation_id], "wait_seconds": 0, "include_output": False}
            )
        )
        assert "output" not in hidden and "output_age_ms" not in hidden
        monkeypatch.setattr("agentnave.mcp_runtime.WAIT_SECONDS", 0.4)
        later = _first(await client.call_tool("wait", {"ids": [invocation_id]}))
        assert later["reason"] == "wait_elapsed"
        assert "output" not in later and "output_age_ms" not in later
        later_peek = _first(
            await client.call_tool("wait", {"ids": [invocation_id], "wait_seconds": 0})
        )
        assert later_peek["progress_heads"] == peek["progress_heads"]
        assert cast(int, later_peek["progress_age_ms"]) > cast(int, peek["progress_age_ms"])
        cancelled = await client.call_tool("cancel", {"id": invocation_id})
        assert _payload(_payload(cancelled.structured_content)["invocation"])["status"] == (
            "cancelled"
        )


@pytest.mark.asyncio
async def test_mcp_lists_lifecycle_and_discovery_tools_with_structured_contracts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    async with Client(mcp) as client:
        result = await client.list_tools()

    assert [tool.name for tool in result.tools] == EXPECTED_TOOLS
    names = json.loads(Path(mcp_runtime.__file__).with_name("tool_names.json").read_text())
    assert names == sorted(tool.name for tool in result.tools)
    import ast

    verify_ast = ast.parse(
        (Path(__file__).resolve().parents[1] / "scripts" / "verify_install.py").read_text(
            encoding="utf-8"
        )
    )
    verify_tools = next(
        ast.literal_eval(node.value)
        for node in verify_ast.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "TOOLS" for t in node.targets)
    )
    assert verify_tools == EXPECTED_TOOLS
    assert all(tool.output_schema is None for tool in result.tools)
    tools = {tool.name: tool for tool in result.tools}
    start = tools["start_agent"].annotations
    assert start is not None and start.open_world_hint is True and start.destructive_hint is True
    start_properties = _payload(tools["start_agent"].input_schema["properties"])
    assert "timeout_seconds" not in start_properties
    assert tools["start_agent"].input_schema["required"] == ["tasks"]
    assert _task_schema(tools["start_agent"].input_schema)["required"] == ["prompt"]
    assert "title" not in tools["start_agent"].input_schema["required"]
    wait_properties = _payload(tools["wait"].input_schema["properties"])
    assert set(wait_properties) == {
        "ids",
        "include_output",
        "wait_seconds",
        "manager_session_id",
        "seq",
        "detail",
        "max_output_chars",
        "cursor",
        "gather",
    }
    assert mcp_server.WAIT_SECONDS == 270
    assert _payload(wait_properties["wait_seconds"])["enum"] == [0, 270, 1500]
    description = str(_payload(wait_properties["wait_seconds"])["description"])
    assert "270s" in description
    assert "background long waits" in description
    assert "1500s" in description
    assert "pass 270" in description
    assert tools["answer_prompt"].input_schema["required"] == [
        "invocation_id",
        "prompt_id",
        "manager_session_id",
    ]
    assert tools["answer_prompt"].annotations is not None
    cancel = tools["cancel"].annotations
    assert cancel is not None and cancel.destructive_hint is True
    for name in ("wait", "list", "list_members", "read_conversation"):
        annotations = tools[name].annotations
        assert annotations is not None and annotations.read_only_hint is True


def test_provider_option_schema_offers_booleans_before_strings() -> None:
    from pydantic import TypeAdapter

    from agentnave.models import ProviderOption

    adapter: TypeAdapter[ProviderOption] = TypeAdapter(ProviderOption)
    # A host that coerces types before validating would turn false into "false" when the
    # string branch comes first, so the schema offers typeless booleans and numbers first.
    schema = adapter.json_schema()
    assert [branch["type"] for branch in schema["anyOf"]] == [
        "boolean",
        "integer",
        "number",
        "string",
    ]
    # The order must not make plain strings or numbers parse as booleans.
    assert adapter.validate_python("true") == "true"
    assert adapter.validate_python("false") == "false"
    assert adapter.validate_python(1) == 1
    assert adapter.validate_python(False) is False


def test_mcp_projection_preserves_user_data_and_array_positions() -> None:
    opaque_fields = (
        "options",
        "provider_options",
        "output",
        "text",
        "prompt",
        "note",
        "notes",
    )
    opaque: dict[str, object] = {
        "empty": "",
        "null": None,
        "list": [],
        "dict": {},
        "nested": {"null": None},
    }
    source: dict[str, object] = {
        "null": None,
        "empty": "",
        "list": [],
        "dict": {"null": None},
        "false": False,
        "zero": 0,
        "items": [None, "", [], {}, {"null": None, "kept": "中文"}],
        **{key: opaque for key in opaque_fields},
    }
    assert without_empty_fields(source) == {
        "false": False,
        "zero": 0,
        "items": [None, "", [], {}, {"kept": "中文"}],
        **{key: opaque for key in opaque_fields},
    }
    # Non-null empty body fields retain their keys; empty options and notes are omitted.
    empty_values: list[object] = [None, [], {}, ""]
    for value in empty_values:
        values = dict.fromkeys(opaque_fields, value)
        kept = {} if value is None else dict.fromkeys(("output", "text", "prompt"), value)
        assert without_empty_fields(values) == kept
    assert source["dict"] == {"null": None}


def _is_container(prop: object, defs: dict[str, object]) -> bool:
    if isinstance(prop, list):
        return any(_is_container(item, defs) for item in cast(list[object], prop))
    if not isinstance(prop, dict):
        return False
    node = cast(dict[str, object], prop)
    ref = node.get("$ref")
    if isinstance(ref, str):
        return _is_container(defs.get(ref.rsplit("/", 1)[-1]), defs)
    if node.get("type") in ("array", "object"):
        return True
    return any(_is_container(node.get(key), defs) for key in ("anyOf", "oneOf", "allOf"))


def _required_containers(
    schema: object, defs: dict[str, object], all_defs: dict[str, object]
) -> set[str]:
    """Required array/object properties that projection could drop when empty."""
    found: set[str] = set()
    if isinstance(schema, list):
        for item in cast(list[object], schema):
            found |= _required_containers(item, defs, all_defs)
        return found
    if not isinstance(schema, dict):
        return found
    node = cast(dict[str, object], schema)
    ref = node.get("$ref")
    if isinstance(ref, str):
        return _required_containers(defs.pop(ref.rsplit("/", 1)[-1], None), defs, all_defs)
    properties = cast(dict[str, dict[str, object]], node.get("properties") or {})
    for name in cast(list[str], node.get("required") or []):
        prop = properties.get(name, {})
        if _is_container(prop, all_defs) and "minItems" not in prop and "minProperties" not in prop:
            found.add(name)
    for value in node.values():
        found |= _required_containers(value, defs, all_defs)
    return found


@pytest.mark.asyncio
async def test_every_required_reply_container_survives_projection() -> None:
    missing: dict[str, set[str]] = {}
    visible = {tool.name for tool in await mcp.list_tools()}
    for tool in await MCPServer.list_tools(mcp):
        if tool.name not in visible:
            continue
        schema = cast(dict[str, object], tool.output_schema or {})
        all_defs = cast(dict[str, object], schema.get("$defs") or {})
        names = {
            name
            for name in _required_containers(schema, dict(all_defs), all_defs)
            if without_empty_fields({name: []}) != {name: []}
        }
        if names:
            missing[tool.name] = names
    assert missing == {}


@pytest.mark.asyncio
async def test_mcp_projection_leaves_error_replies_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text="original error")],
        structured_content={"null": None, "empty": [], "dict": {}},
    )

    async def failed(*_args: object, **_kwargs: object) -> CallToolResult:
        return error

    monkeypatch.setattr(MCPServer, "call_tool", failed)
    assert await mcp.call_tool("list_members", {}) is error


@pytest.mark.asyncio
async def test_mcp_empty_replies_keep_required_containers() -> None:
    async with Client(mcp) as client:
        for name, args, containers in (
            ("list", {}, ("invocations", "conversations", "unavailable")),
            ("list_invocations", {}, ("invocations",)),
            ("wait", {}, ("pending_ids", "updates", "rounds")),
            ("handoff", {}, ("waiting",)),
            ("isolated_dirs", {"action": "list", "manager_session_id": "empty-chat"}, ("items",)),
        ):
            result = await client.call_tool(name, args)
            assert not result.is_error, result.content
            payload = _payload(result.structured_content)
            assert all(payload[key] == [] for key in containers)


@pytest.mark.asyncio
async def test_provider_details_are_disclosed_only_on_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "")
    async with Client(mcp) as client:
        before = await client.list_tools()
        catalog = str(before) + str(client.instructions)
        assert "permission_mode" not in catalog
        assert "list_members" in catalog
        described = await client.call_tool("list_members", {"provider": "codebuddy"})
        assert described.is_error is False
        payload = _payload(_payload(described.structured_content)["provider_details"])
        assert payload["provider"] == "codebuddy"
        assert set(payload) == {"provider", "permitted", "show_permitted", "supported_options"}
        assert "permission_mode" in str(payload["supported_options"])
        assert await client.list_tools() == before
        invalid = await client.call_tool("list_members", {"provider": "unknown"})
        assert invalid.is_error is True


@pytest.mark.asyncio
async def test_an_expanded_cli_names_every_model_it_offers(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    models: dict[str, dict[str, object]] = {"claude": {"models": {"opus": {}}}}
    listed = [{"id": "opus", "label": "Opus 5.6"}, {"id": "claude-opus-5-5", "label": None}]
    (root / "members.json").write_text(json.dumps({"version": 1, "clis": models, "modes": {}}))
    (root / "cli-defaults.json").write_text(
        json.dumps({"version": 1, "clis": {"claude": {"model": "opus", "models": listed}}})
    )

    async def selectable() -> tuple[object, object]:
        async with Client(mcp) as client:
            overview = _payload((await client.call_tool("list_members", {})).structured_content)
            assert "selectable_models" not in overview and "provider_details" not in overview
            single = _payload(
                (await client.call_tool("list_members", {"provider": "claude"})).structured_content
            )
            all_res = _payload(
                (await client.call_tool("list_members", {"provider": "all"})).structured_content
            )
        details = _payload(single["provider_details"])
        claude_all = _payload(_payload(all_res["providers"])["claude"])
        return details["selectable_models"], claude_all["selectable_models"]

    expected_all = {"opus": "Opus 5.6", "claude-opus-5-5": "claude-opus-5-5"}
    assert await selectable() == (expected_all, expected_all)
    # The user's own model list for the CLI narrows it.
    models["claude"]["allowed_models"] = ["opus"]
    (root / "members.json").write_text(json.dumps({"version": 1, "clis": models, "modes": {}}))
    assert await selectable() == ({"opus": "Opus 5.6"}, {"opus": "Opus 5.6"})


@pytest.mark.asyncio
async def test_mcp_starts_and_waits_for_provider_with_structured_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    monkeypatch.setattr("agentnave.mcp_runtime.WAIT_SECONDS", 0.05)

    async with Client(mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "finish"}],
                "cwd": str(tmp_path),
            },
        )
        started_payload = _payload(started.structured_content)
        running_payloads: list[dict[str, object]] = []
        async with asyncio.timeout(3):
            while True:
                finished = await client.call_tool(
                    "wait", {"detail": "full", "ids": [started_payload["invocation_id"]]}
                )
                payload = _first(finished)
                if payload["status"] != "running":
                    break
                running_payloads.append(payload)

    assert len(running_payloads) >= 2
    assert all(payload["reason"] == "wait_elapsed" for payload in running_payloads)
    assert all(
        "output" not in payload and "output_age_ms" not in payload for payload in running_payloads
    )
    finished_payload = _first(finished)
    invocation_result = finished_payload
    assert started.is_error is False
    assert started_payload["status"] == "running"
    assert started_payload["provider"] == "claude"
    assert "model" not in started_payload
    assert "effort" not in started_payload and "elapsed_ms" not in started_payload
    assert "prompt" not in started_payload
    assert finished.is_error is False
    assert finished_payload["reason"] == "finished"
    assert invocation_result["status"] == "succeeded"
    assert invocation_result["output"] == "FINISH"
    assert invocation_result["session_id"] == "session-e2e"


@pytest.mark.asyncio
async def test_mcp_group_round_runs_seats_in_parallel_and_returns_final_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    async with Client(mcp) as client:
        started = await client.call_tool(
            "run_round",
            {
                "title": "Parallel",
                "cwd": str(tmp_path),
                "members": [{"id": s, "provider": "claude"} for s in "ab"],
                "seats": ["a", "b"],
                "order": "parallel",
                "prompt": "compare notes",
                "instructions": {"b": "argue the other side"},
            },
        )
        group_id = _payload(started.structured_content)["group_id"]
        started_payload = _payload(_payload(started.structured_content)["round"])
        assert started_payload["round"] == 1
        assert started_payload["reason"] == "started"
        seats = cast(list[dict[str, object]], started_payload["seats"])
        assert [seat["status"] for seat in seats] == ["running", "running"]
        async with asyncio.timeout(10):
            while True:
                waited = await client.call_tool(
                    "wait", {"ids": [started_payload["round_id"]], "wait_seconds": 270}
                )
                payload = _first(waited, "rounds")
                if payload["status"] != "running":
                    break
        rejected = await client.call_tool(
            "run_round",
            {"group_id": group_id, "seats": ["c"], "order": "serial", "prompt": "x"},
        )
        status_only = await client.call_tool(
            "wait", {"ids": [started_payload["round_id"]], "include_output": False}
        )
        compact = _first(status_only, "rounds")
        assert all("output" not in seat for seat in cast(list[dict[str, object]], compact["seats"]))
        reread = await client.call_tool("wait", {"ids": [started_payload["round_id"]]})
        seats = cast(list[dict[str, object]], _first(reread, "rounds")["seats"])
        assert all("output" not in seat and seat["output_returned"] is True for seat in seats)
        # The text content is the structured result, compact and without empty fields.
        text = reread.content[0]
        assert isinstance(text, TextContent) and "null" not in text.text and "\n" not in text.text

    assert payload["status"] == "finished" and payload["reason"] == "finished"
    outputs = [str(seat["output"]) for seat in cast(list[dict[str, object]], payload["seats"])]
    assert all("COMPARE NOTES" in output for output in outputs)
    assert "ARGUE THE OTHER SIDE" not in outputs[0] and "ARGUE THE OTHER SIDE" in outputs[1]
    assert rejected.is_error is True and "unknown seat ids: c" in str(rejected.content)


@pytest.mark.asyncio
async def test_mcp_round_snapshot_holds_back_finished_answers_until_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    monkeypatch.setattr("agentnave.mcp_runtime.WAIT_SECONDS", 0.05)
    async with Client(mcp) as client:
        started = await client.call_tool(
            "run_round",
            {
                "title": "Snapshot",
                "cwd": str(tmp_path),
                "members": [{"id": s, "provider": "claude"} for s in "ab"],
            },
        )
        group_id = _payload(started.structured_content)["group_id"]
        started = await client.call_tool(
            "run_round",
            {
                "group_id": group_id,
                "seats": ["a", "b"],
                "order": "parallel",
                "prompt": "hello",
                "instructions": {"b": "take a nap"},
            },
        )
        round_id = _payload(_payload(started.structured_content)["round"])["round_id"]
        async with asyncio.timeout(10):
            while True:
                waited = await client.call_tool("wait", {"ids": [round_id]})
                snapshot = cast(list[dict[str, object]], _first(waited, "rounds")["seats"])
                if snapshot[0]["status"] == "succeeded" and "activity" in snapshot[1]:
                    break
        assert "output" not in snapshot[0] and "output_returned" not in snapshot[0]
        assert "output" not in snapshot[1] and "output_age_ms" not in snapshot[1]
        peek = _first(
            await client.call_tool("wait", {"ids": [round_id], "wait_seconds": 0}), "rounds"
        )
        peek_seats = cast(list[dict[str, object]], peek["seats"])
        assert "output" not in peek_seats[0] and "output_returned" not in peek_seats[0]
        assert peek_seats[1]["output"] == "still working"
        hidden = _first(
            await client.call_tool(
                "wait", {"ids": [round_id], "wait_seconds": 0, "include_output": False}
            ),
            "rounds",
        )
        assert all(
            "output" not in seat and "output_age_ms" not in seat
            for seat in cast(list[dict[str, object]], hidden["seats"])
        )
        cancelled = await client.call_tool("cancel", {"id": round_id})
        delivered = _payload(_payload(cancelled.structured_content)["round"])
        assert "HELLO" in str(cast(list[dict[str, object]], delivered["seats"])[0]["output"])


@pytest.mark.asyncio
async def test_mcp_blocked_round_keeps_finished_answers_and_hides_running_tails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    async with Client(mcp) as client:
        started = await client.call_tool(
            "run_round",
            {
                "title": "Mixed states",
                "cwd": str(tmp_path),
                "members": [{"id": s, "provider": "claude"} for s in "ab"],
                "seats": ["a", "b"],
                "order": "serial",
                "prompt": "hello",
                "instructions": {"b": "blocker"},
            },
        )
        round_id = _payload(_payload(started.structured_content)["round"])["round_id"]
        async with asyncio.timeout(5):
            response = await client.call_tool("wait", {"ids": [round_id]})
        assert _payload(response.structured_content)["reason"] == "ready"
        payload = _first(response, "rounds")
        assert payload["status"] == "running"
        finished, blocked = cast(list[dict[str, object]], payload["seats"])
        assert finished["status"] == "succeeded" and "HELLO" in str(finished["output"])
        assert blocked["status"] == "running"
        assert _payload(blocked["error"])["code"] == "authentication_failed"
        assert "activity" in blocked and "output" not in blocked and "output_age_ms" not in blocked
        peek = _first(
            await client.call_tool("wait", {"ids": [round_id], "wait_seconds": 0}), "rounds"
        )
        finished, blocked = cast(list[dict[str, object]], peek["seats"])
        assert finished["output_returned"] is True and "output" not in finished
        assert blocked["progress_heads"] == ["旧" * 200]
        assert "output" not in blocked
        await client.call_tool("cancel", {"id": round_id})


@pytest.mark.asyncio
async def test_mcp_rejects_arbitrary_wait_windows() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("wait", {"ids": ["missing"], "wait_seconds": 45})
        assert result.is_error is True
        assert "0" in str(result.content) and "270" in str(result.content)
        assert "Unknown or expired id" not in str(result.content)


@pytest.mark.asyncio
async def test_long_wait_is_restricted_to_claude_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    async with Client(mcp) as client:
        for host in (Host(), Host("codex", "env"), Host("claude", "env")):
            monkeypatch.setattr(mcp_runtime, "HOST", host)
            result = await client.call_tool("wait", {"ids": ["missing"], "wait_seconds": 1500})
            assert result.is_error is True
            if host.name == "claude":
                assert "Unknown or expired id" in str(result.content)
            else:
                assert "only available in sessions with background long waits enabled" in str(
                    result.content
                )
        # The desktop app inherits the Claude host name but cannot background long calls.
        monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        wait_seconds = _payload(tools["wait"].input_schema["properties"])["wait_seconds"]
        assert _payload(wait_seconds)["enum"] == [0, 270]
        assert "1500" not in str(wait_seconds)
        rejected = await client.call_tool("wait", {"ids": ["missing"], "wait_seconds": 1500})
        assert rejected.is_error is True
        assert "only available in sessions with background long waits enabled" in str(
            rejected.content
        )


@pytest.mark.asyncio
async def test_wait_window_and_sequences_preserve_inbox_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    windows: list[float] = []

    async def elapsed(*args: object) -> tuple[dict[str, object], dict[str, object]]:
        windows.append(cast(float, args[-1]))
        return {}, {}

    async with Client(mcp) as client:
        started = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "provider": "claude", "prompt": "sleep"}],
                        "cwd": str(tmp_path),
                    },
                )
            ).structured_content
        )
        with monkeypatch.context() as patch:
            patch.setattr("agentnave.mcp_tasks._ready_handles", elapsed)
            patch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
            patch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
            for arguments in (
                {"seq": 1},
                {"seq": 2, "wait_seconds": 270},
                {"seq": 3, "wait_seconds": 1500},
            ):
                reply = _payload(
                    (
                        await client.call_tool(
                            "wait", {"ids": [started["invocation_id"]], **arguments}
                        )
                    ).structured_content
                )
                assert reply["reason"] == "wait_elapsed" and reply["seq"] == arguments["seq"]
                assert reply["pending_ids"] == [started["invocation_id"]]
                assert f"seq={int(arguments['seq']) + 1}" in str(reply["next"])
            # Omitting keeps 270 elsewhere, including the Claude desktop app.
            for seq, host, entrypoint in (
                (4, Host("codex", "env"), "cli"),
                (5, Host("claude", "env"), "claude-desktop"),
            ):
                patch.setattr(mcp_runtime, "HOST", host)
                patch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
                reply = _payload(
                    (
                        await client.call_tool(
                            "wait", {"ids": [started["invocation_id"]], "seq": seq}
                        )
                    ).structured_content
                )
                assert reply["reason"] == "wait_elapsed" and reply["seq"] == seq
        assert len(windows) == 5
        assert 1499 < windows[0] <= 1500
        assert 269 < windows[1] <= 270
        assert 1499 < windows[2] <= 1500
        assert all(269 < window <= 270 for window in windows[3:])
        # Reusing seq never replays a response: a later terminal result is still received once.
        await client.call_tool("cancel", {"id": started["invocation_id"]})
        ended = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "provider": "claude", "prompt": "ok"}],
                        "cwd": str(tmp_path),
                    },
                )
            ).structured_content
        )
        reply = _payload((await client.call_tool("wait", {"seq": 2})).structured_content)
        assert reply["reason"] == "ready" and reply["seq"] == 2
        assert (
            _payload(cast(list[object], reply["updates"])[0])["invocation_id"]
            == ended["invocation_id"]
        )
        empty = _payload((await client.call_tool("wait", {"seq": 3})).structured_content)
        assert empty["reason"] == "nothing_pending" and empty["seq"] == 3


@pytest.mark.asyncio
async def test_dispatch_wait_keeps_short_window_in_long_wait_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    windows: list[float] = []

    async def elapsed(*args: object) -> None:
        windows.append(cast(float, args[-1]))

    async with Client(mcp) as client:
        with monkeypatch.context() as patch:
            patch.setattr("agentnave.mcp_gather.until_gathered", elapsed)
            patch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
            patch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
            started = _payload(
                (
                    await client.call_tool(
                        "start_agent",
                        {
                            "tasks": [{"role": "check", "provider": "claude", "prompt": "sleep"}],
                            "cwd": str(tmp_path),
                            "wait": True,
                        },
                    )
                ).structured_content
            )
        assert len(windows) == 1 and 269 < windows[0] <= 270
        assert _payload(started["wait"])["reason"] == "wait_elapsed"
        await client.call_tool("cancel", {"id": started["invocation_id"]})


@pytest.mark.asyncio
async def test_mcp_wait_any_and_list_invocations_expose_handles_without_task_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    monkeypatch.setattr("agentnave.core._FINISHED_RETENTION_SECONDS", 1.0)
    async with Client(mcp) as client:
        starts: list[dict[str, object]] = []
        for prompt in ("sleep", "private task text"):
            started = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "provider": "claude", "prompt": prompt}],
                    "cwd": str(tmp_path),
                    "manager_model": "test-manager",
                    "title": "Task receipt",
                },
            )
            starts.append(_payload(started.structured_content))
        sleeping, finished = (start["invocation_id"] for start in starts)
        # A second run in the same cwd is flagged, never refused.
        assert "warnings" not in starts[0]
        assert str(sleeping) in cast(list[str], starts[1]["warnings"])[0]
        mistaken = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"provider": "claude", "prompt": "x", "session_id": sleeping}],
                "cwd": str(tmp_path),
            },
        )
        assert mistaken.is_error is True and "not a native session" in str(mistaken.content)
        async with asyncio.timeout(3):
            for invalid in ([], [finished, finished], [sleeping, "missing"]):
                rejected = await client.call_tool("wait", {"ids": invalid})
                assert rejected.is_error is True
            ready = await client.call_tool("wait", {"detail": "full", "ids": [sleeping, finished]})
        ready_payload = _payload(ready.structured_content)
        assert ready_payload["reason"] == "ready"
        (update,) = cast(list[dict[str, object]], ready_payload["updates"])
        assert update["invocation_id"] == finished
        assert (update["status"], update["reason"]) == ("succeeded", "finished")
        assert "elapsed_ms" not in update

        listed = _payload((await client.call_tool("list", {})).structured_content)
        active, done = cast(list[dict[str, object]], listed["invocations"])
        assert active["invocation_id"] == sleeping
        assert (active["status"], active["phase"], active["events_seen"]) == (
            "running",
            "running",
            False,
        )
        assert "session_id" not in active
        assert isinstance(done["elapsed_ms"], int)
        assert done == {
            "invocation_id": finished,
            "provider": "claude",
            "cwd": str(tmp_path),
            "status": "succeeded",
            "elapsed_ms": done["elapsed_ms"],
            "events_seen": True,
            "session_id": "session-e2e",
            "result_read": True,
        }
        assert "private task text" not in str(listed).lower()

        async with asyncio.timeout(1):
            peek = await client.call_tool("wait", {"ids": [sleeping], "wait_seconds": 0})
        assert _payload(peek.structured_content)["reason"] == "wait_elapsed"
        monkeypatch.setattr("agentnave.mcp_runtime.WAIT_SECONDS", 0.2)
        elapsed = _payload((await client.call_tool("wait", {"ids": [sleeping]})).structured_content)
        assert elapsed["reason"] == "wait_elapsed"
        (running,) = cast(list[dict[str, object]], elapsed["updates"])
        assert (running["invocation_id"], running["status"]) == (sleeping, "running")
        await asyncio.sleep(1.0)
        # The relay's unlisted probe reports the same handles and whether a restart is safe.
        listed = _payload((await client.call_tool("list_invocations", {})).structured_content)
        assert [
            item["invocation_id"] for item in cast(list[dict[str, object]], listed["invocations"])
        ] == [sleeping]
        assert listed["restart_safe"] is False  # the sleeping task still holds its history
        await client.call_tool("cancel", {"id": sleeping})


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["汉" * 25, "🚀" * 25, "a" * 49])
async def test_mcp_rejects_titles_wider_than_one_short_line(tmp_path: Path, title: str) -> None:
    async with Client(mcp) as client:
        task = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "codex", "prompt": "x"}],
                "cwd": str(tmp_path),
                "title": title,
            },
        )
        show = await client.call_tool("run_round", {"prompt": "x", "title": title})
        one_seat = await client.call_tool(
            "run_round",
            {"title": "ok", "members": [{"id": "a", "provider": "claude"}]},
        )

    for result in (task, show):
        assert result.is_error is True
        text = cast(TextContent, result.content[0]).text
        assert "within 48" in text
        assert all(noise not in text for noise in ("validation error", "input_value", "http", "\n"))
    assert one_seat.is_error is True
    seat_text = cast(TextContent, one_seat.content[0]).text
    assert "members" in seat_text and "at least 2" in seat_text and "got 1" in seat_text
    assert all(noise not in seat_text for noise in ("validation error", "input_value", "http"))


@pytest.mark.asyncio
async def test_mcp_schema_rejects_invalid_provider_with_actionable_error(tmp_path: Path) -> None:
    async with Client(mcp) as client:
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "unknown", "prompt": "finish"}],
                "cwd": str(tmp_path),
            },
        )

    assert result.is_error is True
    assert result.content
    assert isinstance(result.content[0], TextContent)
    assert "antigravity" in result.content[0].text
    assert "claude" in result.content[0].text
    assert "codebuddy" in result.content[0].text
    assert "codex" in result.content[0].text
    assert "grok" in result.content[0].text
    assert "pi" in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("cwd", ["relative", "~", "~missing-user", "option"])
async def test_mcp_rejects_non_absolute_cwd_with_retry_guidance(cwd: str) -> None:
    async with Client(mcp) as client:
        result = await client.call_tool(
            "start_agent",
            {"tasks": [{"role": "check", "provider": "claude", "prompt": "finish"}], "cwd": cwd},
        )

    assert result.is_error is True
    assert result.content
    assert isinstance(result.content[0], TextContent)
    assert "absolute" in result.content[0].text
    assert "retry" in result.content[0].text
    assert "Supported " not in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "options", "message"),
    [
        ("grok", {"unsupported_probe": True}, "unsupported grok options"),
        ("codex", {"approve_for_me": "true"}, "must be a boolean"),
        ("antigravity", {"sandbox": "true"}, "must be boolean"),
    ],
)
async def test_mcp_rejects_invalid_options_before_starting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    options: dict[str, str | bool],
    message: str,
) -> None:
    def unexpected_temp_file(*_args: object, **_kwargs: object) -> tuple[int, str]:
        pytest.fail("invalid options must not create a prompt file")

    monkeypatch.setattr("agentnave.adapters.grok.tempfile.mkstemp", unexpected_temp_file)
    async with Client(mcp) as client:
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "provider": provider,
                        "prompt": "finish",
                        "provider_options": options,
                    }
                ],
                "cwd": str(tmp_path),
            },
        )

    assert result.is_error is True
    assert message in str(result.content)
    assert f"Supported {provider} options: model, effort," in str(result.content)
    assert "Correct the arguments and retry" in str(result.content)
    assert "invocation_id" not in (result.structured_content or {})


@pytest.mark.asyncio
async def test_mcp_rejects_arguments_outside_the_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENTNAVE_HOST_SESSION_ID")
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "provider": "pi",
                        "prompt": "finish",
                        "model": "m",
                        "effort": "max",
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        listed = _payload((await client.call_tool("list_invocations", {})).structured_content)

    assert tools["start_agent"].input_schema["additionalProperties"] is False
    assert result.is_error is True
    assert "needs manager_session_id" in str(result.content)
    async with Client(mcp) as client:
        invalid = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "check", "effort": "max", "model": "m"}],
                "manager_session_id": "boss",
            },
        )
    assert invalid.is_error
    assert "tasks.0.effort" in str(invalid.content) and "tasks.0.model" in str(invalid.content)
    assert "needs manager_session_id" in str(result.content)
    assert listed["invocations"] == []


@pytest.mark.asyncio
async def test_mcp_reports_preparation_io_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied_temp_file(*_args: object, **_kwargs: object) -> tuple[int, str]:
        raise PermissionError("temporary directory is not writable")

    monkeypatch.setattr("agentnave.adapters.grok.tempfile.mkstemp", denied_temp_file)
    async with Client(mcp) as client:
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "grok", "prompt": "finish"}],
                "cwd": str(tmp_path),
            },
        )

    assert result.is_error is True
    assert "Unable to prepare or save the task" in str(result.content)
    assert "then retry" in str(result.content) and "call list" in str(result.content)
    assert "Invalid invocation request" not in str(result.content)


@pytest.mark.asyncio
async def test_mcp_expired_invocation_returns_tool_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    monkeypatch.setattr("agentnave.core._FINISHED_RETENTION_SECONDS", 0.5)
    async with Client(mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "complete"}],
                "cwd": str(tmp_path),
            },
        )
        invocation_id = _payload(started.structured_content)["invocation_id"]
        finished = await client.call_tool("wait", {"ids": [invocation_id]})
        assert _first(finished)["status"] == "succeeded"
        await asyncio.sleep(0.6)
        for tool, arguments in (
            ("wait", {"ids": [invocation_id]}),
            ("cancel", {"id": invocation_id}),
        ):
            expired = await client.call_tool(tool, arguments)
            assert expired.is_error
            assert "expired" in str(expired.content)
            assert "seven days" in str(expired.content)


@pytest.mark.asyncio
async def test_mcp_unknown_invocation_error_tells_agent_how_to_recover() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("wait", {"ids": ["missing"]})

    assert result.is_error is True
    assert result.content
    assert isinstance(result.content[0], TextContent)
    assert "start_agent" in result.content[0].text
    assert "MCP server session" in result.content[0].text


@pytest.mark.asyncio
async def test_mcp_provider_launch_failure_is_structured_and_hides_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    async with Client(mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "finish"}],
                "cwd": str(tmp_path),
            },
        )
        invocation_id = _payload(started.structured_content)["invocation_id"]
        finished = await client.call_tool("wait", {"ids": [invocation_id]})

    invocation_result = _first(finished)
    error = _payload(invocation_result["error"])
    assert finished.is_error is False
    assert invocation_result["status"] == "failed"
    assert error["code"] == "launch_error"
    assert "Traceback" not in str(finished.content)
    assert str(tmp_path) not in str(finished.content)


@pytest.mark.asyncio
async def test_stdio_entrypoint_exposes_mcp_tools(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    parameters = StdioServerParameters(
        command=sys.executable,
        args=_server_args("agentnave.mcp_server"),
        env={"HOME": str(home), "USERPROFILE": str(home)},
        cwd=tmp_path,
    )
    async with Client(parameters) as client:
        assert client.server_info is not None
        assert client.server_info.name == "AgentNave"
        assert client.server_info.version == __version__
        result = await client.list_tools()
    # Discovery alone does not initialize history or write to the working directory.
    assert sorted(tmp_path.iterdir()) == [home] and not any(home.iterdir())

    assert [tool.name for tool in result.tools] == EXPECTED_TOOLS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "excluded",
    [" CODEX, codex, ", "acp,antigravity,claude,codebuddy,codex,deepseek,grok,opencode,pi,zcode"],
)
async def test_stdio_enforces_host_exclusions_before_launch(
    excluded: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    (tmp_path / "data").mkdir()
    marker = tmp_path / "codex-started"
    fake_codex = tmp_path / "codex"
    fake_codex.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    fake_codex.chmod(0o755)
    parameters = StdioServerParameters(
        command=sys.executable,
        args=_server_args("agentnave.mcp_server"),
        env={
            "PATH": os.environ["PATH"],
            "AGENTNAVE_EXCLUDED_PROVIDERS": excluded,
            "AGENTNAVE_DATA_DIR": str(tmp_path / "data"),
            "AGENTNAVE_HOST_SESSION_ID": "test-chat",
        },
    )
    async with Client(parameters) as client:
        tools = (await client.list_tools()).tools
        description = str(tools[0].input_schema)
        assert client.instructions is not None
        assert "manager_session_id" in client.instructions
        assert "Supervisor chat ID: this chat's" in description
        described = await client.call_tool("list_members", {"provider": "codex"})
        details = _payload(_payload(described.structured_content)["provider_details"])
        assert details["permitted"] is False
        rejected = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "codex", "prompt": "finish"}],
                "cwd": str(tmp_path),
            },
        )
        assert rejected.is_error is True
        assert "excluded by this host" in str(rejected.content)
        grouped = await client.call_tool(
            "run_round",
            {
                "title": "Excluded",
                "cwd": str(tmp_path),
                "members": [{"id": p, "provider": p} for p in ("codex", "grok")],
            },
        )
        assert grouped.is_error is False  # exclusions limit start_agent, not group seats
        assert not marker.exists()
        if "claude" in excluded:
            assert "Providers permitted by this host configuration: none" in str(rejected.content)
        else:
            started = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "provider": "claude", "prompt": "finish"}],
                    "cwd": str(tmp_path),
                },
            )
            assert started.is_error is False
            finished = await client.call_tool(
                "wait", {"ids": [_payload(started.structured_content)["invocation_id"]]}
            )
            assert _first(finished)["output"] == "FINISH"


def test_stdio_rejects_unknown_exclusion_configuration() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "agentnave.mcp_server"],
        env={**os.environ, "AGENTNAVE_EXCLUDED_PROVIDERS": "devin,codxe"},
        input="",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert completed.returncode != 0
    assert completed.stdout == ""
    assert "Unknown AGENTNAVE_EXCLUDED_PROVIDERS: codxe" in completed.stderr


@pytest.mark.asyncio
async def test_dispatched_entrypoint_keeps_tools_with_unreadable_host_ancestry(
    tmp_path: Path,
) -> None:
    bootstrap = """
import os
from agentnave import host
os.environ.pop('AGENTNAVE_HOST', None)
def denied(_pid):
    raise PermissionError('ancestor identity denied')
host.read_process_parent = denied
host.read_process_argv = denied
from agentnave.mcp_server import main
main()
"""
    supervised = await spawn_process(
        (sys.executable, "-c", bootstrap),
        tmp_path,
        extra_env={"AGENTNAVE_DATA_DIR": str(tmp_path / "data")},
    )
    try:
        assert supervised.process.stdin is not None
        assert supervised.process.stdout is not None
        stdin, stdout = supervised.process.stdin, supervised.process.stdout

        async def send(message: dict[str, object]) -> None:
            stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode("utf-8") + b"\n")
            await stdin.drain()

        async def receive(expected_id: int) -> dict[str, Any]:
            while True:
                line = await stdout.readline()
                assert line, "MCP server closed stdout before replying"
                message = cast(dict[str, Any], json.loads(line))
                if message.get("id") == expected_id:
                    return message

        async with asyncio.timeout(15):
            await send(
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1"},
                    },
                }
            )
            init_reply = await receive(1)
            assert "result" in init_reply, init_reply
            await send({"method": "notifications/initialized"})
            await send({"id": 2, "method": "tools/list", "params": {}})
            tools_reply = await receive(2)
            assert "result" in tools_reply, tools_reply
            assert [tool["name"] for tool in tools_reply["result"]["tools"]] == EXPECTED_TOOLS
        async with asyncio.timeout(15):
            stdin.close()
            completion = await supervised.completion
            assert completion.returncode == 0
    finally:
        await terminate_process_tree(supervised.process, grace_seconds=0.01)
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_members_read_missing_and_fresh_files_without_preparing_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from agentnave.adapters.antigravity import AntigravityAdapter
    from agentnave.adapters.grok import GrokAdapter
    from agentnave.host import Host

    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"codex"}))
    monkeypatch.setattr(mcp_runtime, "HOST", Host(name="claude", source="env"))

    def no_prepare(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("list_members must not prepare CLI commands")

    monkeypatch.setattr(GrokAdapter, "prepare", no_prepare)
    monkeypatch.setattr(AntigravityAdapter, "prepare", no_prepare)
    async with Client(mcp) as client:
        missing = await client.call_tool("list_members", {})
        assert not missing.is_error
        missing_payload = _payload(missing.structured_content)
        assert missing_payload["configured"] is False
        missing_providers = _payload(missing_payload["providers"])
        missing_task = cast(list[str], missing_providers["task"])
        missing_disc = cast(list[str], missing_providers["discussion"])
        assert "codex" not in missing_task and "codex" in missing_disc
        assert set(missing_task) <= set(missing_disc)
        assert "members" not in missing_payload
        assert "accounts" not in missing_payload and "permissions" not in missing_payload
        assert "restricted" not in missing_payload and "modes" not in missing_payload
        assert not root.exists()
        root.mkdir()
        clis: dict[str, dict[str, dict[str, dict[str, object]]]] = {
            provider: {"models": {"chosen": {"effort": "high", "notes": "核验"}}}
            for provider in ("codex", "claude", "codebuddy", "grok", "antigravity", "pi")
        }
        document: dict[str, object] = {
            "version": 1,
            "clis": clis,
            "modes": {},
            "defaults": {"discussion": {"codex": "chosen"}},
        }
        clis["antigravity"]["models"]["chosen"] = {"options": {"sandbox": True}}
        clis["codex"]["models"]["bad-option"] = {"options": {"unknown": True}}
        clis["codex"]["models"]["bad-type"] = {"options": {"approve_for_me": "true"}}
        clis["antigravity"]["models"]["bad-restricted"] = {
            "options": {"restricted_tools": True, "sandbox": True}
        }  # restricted_tools is no option since ADR-0136
        seats = {
            "correctness-reviewer": {"provider": "grok", "model": "chosen", "effort": "high"},
            "correctness-reviewer-easy": {"provider": "grok", "model": "gone"},
            "security-reviewer": {"provider": "codex", "model": "chosen"},
        }
        roles = {
            "version": 1,
            "preset": "split",
            "explorer": {"easy": {"provider": "claude", "model": "chosen"}},
            "worker": {"hard": {"provider": "codex", "model": "chosen", "effort": "high"}},
        }
        write_group_seats(root / "orchestration.json", roles)
        (root / "review.json").write_text("{", encoding="utf-8")
        content = json.dumps(document, ensure_ascii=False)
        path = root / "members.json"
        path.write_text(content, encoding="utf-8")
        listed = await client.call_tool("list_members", {})
        assert not listed.is_error
        broken = _payload(listed.structured_content)
        assert "review" not in broken and "review.json" in cast(str, broken["review_error"])
        (root / "review.json").write_text(json.dumps({"version": 1, "seats": seats}))
        listed = await client.call_tool("list_members", {})
        review = cast(dict[str, dict[str, object]], _payload(listed.structured_content)["review"])
        assert set(review) == {"review-main", "review-quick", "review-verify"}
        assert "available" not in review["review-main"]
        assert review["review-main"]["candidates"] == 1 and review["review-main"]["usable"] == 1
        assert "native" not in review["review-main"]
        review_main_detail = _payload(
            _payload(
                (await client.call_tool("list_members", {"seat": "review-main"})).structured_content
            )["seat"]
        )
        assert (
            cast(list[dict[str, object]], review_main_detail["candidates"])[0]["effort"] == "high"
        )
        assert review["review-verify"]["available"] is False
        assert _payload(review["review-verify"]["replacement"])["provider"] == "claude"
        assert review["review-verify"]["reason"] == "CLI is excluded by this host"
        orchestration = cast(
            dict[str, dict[str, dict[str, object]]],
            _payload(listed.structured_content)["orchestration"],
        )
        # The host's own CLI goes to its built-in subagent rather than being unavailable.
        assert "available" not in orchestration["explorer"]["easy"]
        assert orchestration["explorer"]["easy"]["native"] is True
        assert orchestration["explorer"]["easy"]["model"] == "chosen"
        assert orchestration["worker"]["hard"]["available"] is False
        assert orchestration["worker"]["hard"]["usable"] == 0
        worker_hard_detail = _payload(
            _payload(
                (await client.call_tool("list_members", {"seat": "worker-hard"})).structured_content
            )["seat"]
        )
        assert (
            cast(list[dict[str, object]], worker_hard_detail["candidates"])[0]["effort"] == "high"
        )
        assert review["review-verify"]["alternatives"] == [
            "claude",
            "codebuddy",
            "grok",
            "antigravity",
            "pi",
        ]
        # An unrestricted task mode accepts any model.
        assert "available" not in review["review-quick"]
        assert "alternatives" not in review["review-quick"]
        payload = _payload(listed.structured_content)
        assert "modes" not in payload and payload["restricted"] == ["task"]
        assert (
            "members" not in payload and "accounts" not in payload and "permissions" not in payload
        )
        # ADR-0174: overview lists available provider names by mode; errors stay surfaced.
        # With empty `modes: {}`, cli_confirmed accepts all installed non-excluded CLIs for tasks
        # (including deepseek and zcode) and discussion is unrestricted.
        assert payload["providers"] == {
            "task": [
                "claude",
                "codebuddy",
                "grok",
                "antigravity",
                "pi",
                "acp",
                "deepseek",
                "opencode",
                "zcode",
            ],
            "discussion": [
                "codex",
                "claude",
                "codebuddy",
                "grok",
                "antigravity",
                "pi",
                "acp",
                "deepseek",
                "opencode",
                "zcode",
            ],
        }
        assert set(_payload(payload["provider_errors"])) == {"codex", "antigravity"}
        expanded = _payload(
            (await client.call_tool("list_members", {"provider": "codex"})).structured_content
        )
        rows = cast(list[dict[str, object]], expanded["members"])
        assert [row["model"] for row in rows] == ["chosen", "bad-option", "bad-type"]
        assert all("provider" not in row and "accounts" not in row for row in rows)
        assert "error" not in rows[0] and all(row["error"] for row in rows[1:])
        assert rows[0]["default"] == ["discussion"] and rows[0]["modes"] == ["discussion"]
        assert expanded["available_modes"] == ["discussion"]
        assert _payload(expanded["provider_details"])["provider"] == "codex"
        # Asking about one CLI leaves the configured seats and review slots out.
        assert expanded.get("review") in (None, {})
        assert "orchestration" not in expanded
        assert expanded.get("meeting") is None
        assert path.read_text(encoding="utf-8") == content
        assert sorted(root.iterdir()) == [
            path,
            root / "orchestration.json",
            root / "review.json",
            root / "seats.json",
        ]

        def installed(adapter: AdapterHooks) -> bool:
            return adapter.name != "claude"

        monkeypatch.setattr(AdapterHooks, "is_installed", installed)
        uninstalled = _payload((await client.call_tool("list_members", {})).structured_content)
        uninstalled_providers = _payload(uninstalled["providers"])
        assert "claude" not in cast(list[str], uninstalled_providers["task"])
        assert "claude" not in cast(list[str], uninstalled_providers["discussion"])
        assert _payload(uninstalled["provider_errors"])["claude"] == "CLI is not installed"
        uninstalled_claude = _payload(
            (await client.call_tool("list_members", {"provider": "claude"})).structured_content
        )
        assert uninstalled_claude["installed"] is False
        assert uninstalled_claude["available_modes"] == []
        native_review = _payload(
            _payload(_payload(uninstalled["orchestration"])["explorer"])["easy"]
        )
        assert native_review["native"] is True and "available" not in native_review
        replacement = _payload(
            _payload(_payload(uninstalled["review"])["review-verify"])["replacement"]
        )
        assert replacement["provider"] == "codebuddy"
        path.write_text('{"version": 1, "clis": {}, "modes": {"discussion": {}}}', encoding="utf-8")
        fresh = _payload((await client.call_tool("list_members", {})).structured_content)
        assert fresh["configured"] is True
        # discussion is restricted to {}, while omitted modes.task leaves installed non-excluded CLIs confirmed.
        assert fresh["providers"] == {
            "task": [
                "acp",
                "antigravity",
                "codebuddy",
                "deepseek",
                "grok",
                "opencode",
                "pi",
                "zcode",
            ],
            "discussion": [],
        }
        assert fresh["restricted"] == ["task", "discussion"]
        # The App file currently accepts an empty model key; its reply must still validate.
        path.write_text(
            json.dumps({"version": 1, "clis": {"claude": {"models": {"": {}}}}, "modes": {}})
        )
        empty_model = _payload(
            (await client.call_tool("list_members", {"provider": "claude"})).structured_content
        )
        member = cast(list[dict[str, object]], empty_model["members"])[0]
        assert not {"model", "options", "notes"}.intersection(member)
        assert "cli_options" not in empty_model


@pytest.mark.asyncio
async def test_members_report_corrupt_files_without_overwriting_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    path = tmp_path / "members.json"
    async with Client(mcp) as client:
        for content in (
            "{",
            '{"version": 2, "clis": {}, "modes": {}}',
            '{"version": true, "clis": {}, "modes": {}}',
            '{"version": 1, "clis": {"claude": {"models": {"chosen": {"options": {"model": "bad"}}}}}, "modes": {}}',
            '{"version": 1, "clis": {}, "modes": {"task": {"unknown": {"models": []}}}}',
        ):
            path.write_text(content, encoding="utf-8")
            result = await client.call_tool("list_members", {})
            assert result.is_error and "members.json" in str(result.content)
            assert "AgentNave App" in str(result.content)
            for tool, arguments in (
                (
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "provider": "claude", "prompt": "x"}],
                        "cwd": str(tmp_path),
                    },
                ),
                (
                    "run_round",
                    {
                        "title": "Broken",
                        "cwd": str(tmp_path),
                        "members": [
                            {"id": "a", "provider": "claude"},
                            {"id": "b", "provider": "claude"},
                        ],
                    },
                ),
            ):
                rejected = await client.call_tool(tool, arguments)
                assert rejected.is_error and "AgentNave App" in str(rejected.content)
                assert "Invalid invocation request" not in str(rejected.content)
                assert "Correct the arguments" not in str(rejected.content)
                assert "Supported " not in str(rejected.content)
            assert path.read_text(encoding="utf-8") == content
        path.write_bytes(b"\xff")
        result = await client.call_tool("list_members", {})
        assert result.is_error and "members.json" in str(result.content)


@pytest.mark.asyncio
async def test_members_apply_defaults_and_enforce_each_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    path = tmp_path / "members.json"
    document: dict[str, object] = {
        "version": 1,
        "clis": {
            "claude": {
                "models": {
                    "chosen": {
                        "efforts": ["low", "medium", "high"],
                        "effort": "high",
                        "options": {"permission_mode": "default"},
                        "notes": "共享",
                    }
                }
            }
        },
        "modes": {
            "task": {
                "claude": {
                    "models": ["chosen"],
                    "default": "chosen",
                    "overrides": {
                        "chosen": {
                            "effort": "medium",
                            "efforts": ["medium", "high"],
                            "options": {"agent": "reviewer"},
                            "notes": "任务",
                        }
                    },
                }
            },
            "discussion": {"claude": {"models": [], "default": "chosen"}},
        },
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    async with Client(mcp) as client:

        async def start(
            options: dict[str, object],
            session_id: str | None = None,
            role: str | None = None,
            seat: str | None = None,
            provider: str | None = "claude",
            access: str | None = None,
        ) -> dict[str, object]:
            result = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "provider": provider,
                            "prompt": "ok",
                            "provider_options": options,
                            "session_id": session_id,
                            "role": role if session_id else role or "check",
                            "seat": seat,
                            "access": access,
                        }
                    ],
                    "cwd": str(tmp_path),
                },
            )
            assert not result.is_error, result.content
            payload = _payload(result.structured_content)
            await client.call_tool("wait", {"ids": [payload["invocation_id"]]})
            return payload

        monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
        summary = _payload((await client.call_tool("list_members", {})).structured_content)
        assert "members" not in summary
        assert summary["providers"] == {"task": [], "discussion": ["claude"]}
        listed = _payload(
            (await client.call_tool("list_members", {"provider": "claude"})).structured_content
        )
        assert listed["restricted"] == ["task", "discussion"]
        assert listed["available_modes"] == ["discussion"]
        assert _payload(listed["provider_details"])["any_model"] == ["discussion"]
        members = cast(list[dict[str, object]], listed["members"])
        task_member, discussion_member = members
        assert task_member == {
            "model": "chosen",
            "default": ["task"],
            "effort": "medium",
            "efforts": ["medium", "high"],
            "options": {"agent": "reviewer"},
            "notes": "任务",
            "modes": [],
        }
        assert discussion_member["effort"] == "high"
        assert discussion_member["default"] == ["discussion"]
        assert discussion_member["modes"] == ["discussion"]
        monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
        defaulted = await start({})
        assert defaulted["model"] == "chosen" and defaulted["effort"] == "medium"
        # Routine internal defaults are omitted on successful start_agent receipts.
        assert "defaults_applied" not in defaulted
        resumed = await start({}, "session-e2e")
        # A resumed thread keeps its own model and effort; the App still fills the rest.
        assert resumed["model"] == "chosen" and resumed["effort"] == "medium"
        assert resumed["defaults_applied"] == ["effort (session_id history)"]
        explicit = await start({"model": "chosen", "effort": "high", "agent": "explicit"})
        assert "defaults_applied" not in explicit and explicit["effort"] == "high"
        # Old CLI-wide settings are ignored even if their file is malformed.
        (tmp_path / "cli-options.json").write_text("{")
        wide = await start({"model": "chosen"})
        assert "defaults_applied" not in wide and wide["effort"] == "medium"
        # A review or Explorer/Worker role brings the seat the user picked for this CLI.
        seat = {"provider": "claude", "model": "chosen", "effort": "high"}
        (tmp_path / "review.json").write_text(
            json.dumps({"version": 1, "seats": {"correctness-reviewer": seat}})
        )
        write_group_seats(
            tmp_path / "orchestration.json",
            {
                "version": 1,
                "preset": "split",
                "worker": {"easy": seat},
                "explorer": {"hard": seat},
            },
        )
        seated = await start({}, role="correctness-reviewer")
        assert seated["effort"] == "high"
        assert seated["defaults_applied"] == [
            "seat (legacy alias 'correctness-reviewer' -> 'review-main')",
        ]
        assert "Deprecated review role" in str(seated.get("warnings"))
        assert seated["access"] == "read"
        rejected = await client.call_tool(
            "start_agent",
            dispatch_args(
                {"prompt": "ok", "cwd": str(tmp_path), "seat": "review-main", "access": "write"}
            ),
        )
        assert rejected.is_error and "read-only" in str(rejected.content)
        # Passing seat="review-main" keeps role strictly as a display label (no legacy warning).
        direct_review = await start({}, seat="review-main", role="security-reviewer")
        assert "defaults_applied" not in direct_review and direct_review["access"] == "read"
        assert "warnings" not in direct_review
        # An Explorer/Worker name in role is only a label, even with a configured seat.
        missing_model = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"provider": "claude", "prompt": "ok", "role": "worker-easy"}],
                "cwd": str(tmp_path),
            },
        )
        assert missing_model.is_error and "Model is required" in str(missing_model.content)
        labelled = await start({"model": "chosen"}, role="worker-easy")
        assert "defaults_applied" not in labelled and labelled["effort"] == "high"
        assert labelled["model"] == "chosen" and "access" not in labelled
        label_only = await client.call_tool(
            "start_agent",
            {"tasks": [{"prompt": "ok", "role": "worker-easy"}], "cwd": str(tmp_path)},
        )
        assert label_only.is_error and "Pass provider" in str(label_only.content)
        worker = await start({"effort": "medium"}, seat="worker-easy")
        assert worker["effort"] == "medium"
        assert "defaults_applied" not in worker
        assert worker["access"] == "write"
        explorer = await start({"model": "chosen"}, seat="explorer-easy")
        assert "defaults_applied" not in explorer and explorer["access"] == "read"
        # seat picks the difficulty, so role stays free for the desk's own words.
        named = await start({}, role="接手方视角", seat="worker-easy")
        assert named["model"] == "chosen" and named["access"] == "write"
        inferred = await start({}, role="实现参数推断", seat="worker-easy", provider=None)
        assert inferred["provider"] == "claude" and inferred["access"] == "write"
        review = await start({}, role="correctness-reviewer", provider=None)
        assert review["access"] == "read"
        # A seat's access is only a default. A Worker investigating read-only gets the
        # read-only instruction, and an Explorer thread may turn to writing when resumed.
        investigating = await start({}, seat="worker-easy", access="read")
        assert investigating["access"] == "read"
        await start({"model": "chosen"}, seat="explorer-hard")
        turned = await start({}, session_id="session-e2e", access="write")
        assert turned["access"] == "write"
        # Omitted again on the next resume, the seat gives its default back.
        assert (await start({}, session_id="session-e2e"))["access"] == "read"
        # The current host's off override suppresses role defaults without deleting saved seats.
        from agentnave.host import Host

        monkeypatch.setattr(mcp_runtime, "HOST", Host("grok", "env"))
        write_group_seats(
            tmp_path / "orchestration.json",
            {
                "version": 1,
                "preset": "split",
                "apps": {"grok": "off"},
                "worker": {"easy": seat},
                "explorer": {"hard": seat},
            },
        )
        disabled = _payload((await client.call_tool("list_members", {})).structured_content)
        assert disabled["orchestration"] == {"enabled": False, "picker": "boss"}
        for name in ("worker-easy", "explorer-hard"):
            rejected = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {"role": "check", "prompt": "ok", "provider": "claude", "seat": name}
                    ],
                    "cwd": str(tmp_path),
                },
            )
            assert rejected.is_error and "not enabled" in str(rejected.content)
        (tmp_path / "review.json").write_text(
            json.dumps(
                {"version": 1, "seats": {"correctness-reviewer": {**seat, "provider": "codex"}}}
            )
        )
        assert (await start({}, role="correctness-reviewer"))["defaults_applied"] == [
            "seat (legacy alias 'correctness-reviewer' -> 'review-main')",
        ]
        (tmp_path / "review.json").write_text(
            json.dumps({"version": 1, "seats": {"correctness-reviewer": {**seat, "effort": "low"}}})
        )
        # The seat is the user's pick for the role: the task members' effort range does not bind it.
        assert (await start({}, role="correctness-reviewer"))["effort"] == "low"
        assert (await start({"model": "chosen", "effort": "medium"}, role="correctness-reviewer"))[
            "effort"
        ] == "medium"
        (tmp_path / "review.json").unlink()
        (tmp_path / "orchestration.json").unlink()
        for options in ({"model": "outside"}, {"effort": "low"}, {"unknown": True}):
            result = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "role": "check",
                            "provider": "claude",
                            "prompt": "ok",
                            "provider_options": options,
                        }
                    ],
                    "cwd": str(tmp_path),
                },
            )
            assert result.is_error
        rejected = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "codex", "prompt": "ok"}],
                "cwd": str(tmp_path),
            },
        )
        assert rejected.is_error and "claude/chosen" in str(rejected.content)
        monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
        rejected = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "ok"}],
                "cwd": str(tmp_path),
            },
        )
        assert rejected.is_error and "excluded by this host" in str(rejected.content)
        assert mcp_runtime.provider_selection() in str(rejected.content)
        # The list names what the refusal was based on, not what was allowed at startup.
        assert "Excluded providers: claude." in str(rejected.content)
        grouped = await client.call_tool(
            "run_round",
            {
                "title": "Defaults",
                "cwd": str(tmp_path),
                "members": [
                    {"id": "a", "provider": "claude"},
                    {"id": "b", "provider": "claude", "provider_options": {"model": "outside"}},
                ],
            },
        )
        assert not grouped.is_error, grouped.content
        seats = cast(list[dict[str, object]], _payload(grouped.structured_content)["members"])
        assert seats[0]["model"] == "chosen" and seats[0]["effort"] == "high"
        assert seats[0]["defaults_applied"] == [
            "model",
            "effort",
            "permission_mode",
            "permission_fallback",
        ]
        assert seats[1]["model"] == "outside" and "effort" not in seats[1]
        cast(dict[str, object], document["modes"])["discussion"] = {}
        path.write_text(json.dumps(document), encoding="utf-8")
        rejected = await client.call_tool(
            "run_round",
            {
                "title": "Restricted",
                "cwd": str(tmp_path),
                "members": [{"id": "a", "provider": "claude"}, {"id": "b", "provider": "claude"}],
            },
        )
        assert rejected.is_error and "allowed members: none" in str(rejected.content)


def test_host_startup_merges_exclusions_and_reports_identity(tmp_path: Path) -> None:
    import json

    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"AGENTNAVE_HOST", "AGENTNAVE_EXCLUDED_PROVIDERS"}
    }
    environment.update(AGENTNAVE_HOST="workbuddy", AGENTNAVE_EXCLUDED_PROVIDERS="grok")
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import asyncio, json; from agentnave import mcp_runtime as r, mcp_server as s; "
            "print(json.dumps([asyncio.run(s.list_members()).model_dump(mode='json'), "
            "asyncio.run(s.list_members('codebuddy')).model_dump(mode='json'), "
            "sorted(r.EXCLUDED_PROVIDERS), r.provider_selection()]))",
        ],
        env=environment,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    overview, description, excluded, instructions = json.loads(completed.stdout)
    assert overview["host"] == "workbuddy" and overview["host_source"] == "env"
    assert description["provider_details"]["permitted"] is False
    assert excluded == ["codebuddy", "grok"]
    assert "Excluded providers: codebuddy, grok" in instructions
    environment["AGENTNAVE_HOST"] = "unknown"
    invalid = subprocess.run(
        [sys.executable, "-c", "import agentnave.mcp_server"],
        env=environment,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert invalid.returncode != 0 and "Unknown AGENTNAVE_HOST" in invalid.stderr


@pytest.mark.asyncio
async def test_cooldown_rejects_task_and_new_meeting_before_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health
    from agentnave.db import Database

    root = tmp_path / "data"
    provider_health.record(root, "claude", "auth")
    async with Client(mcp) as client:
        for name, arguments in (
            (
                "start_agent",
                {
                    "tasks": [{"role": "check", "provider": "claude", "prompt": "ok"}],
                    "cwd": str(tmp_path),
                },
            ),
            (
                "run_round",
                {
                    "title": "Blocked",
                    "cwd": str(tmp_path),
                    "prompt": "work",
                    "seats": ["a", "b"],
                    "members": [{"id": s, "provider": "claude"} for s in "ab"],
                },
            ),
        ):
            result = await client.call_tool(name, arguments)
            assert result.is_error and "auth" in str(result.content)
            assert "replacement" in str(result.content) and "until" in str(result.content)
        assert Database(root).revisions() == {}
        # Creating a room without starting seats remains possible during cooldown.
        room = await client.call_tool(
            "run_round",
            {
                "title": "Idle",
                "cwd": str(tmp_path),
                "members": [{"id": s, "provider": "claude"} for s in "ab"],
            },
        )
        assert not room.is_error
        group_id = str(_payload(room.structured_content)["group_id"])
        before, _ = Database(root).load(group_id)
        rejected = await client.call_tool(
            "run_round",
            {
                "group_id": group_id,
                "prompt": "work",
                "seats": ["a"],
                "forward": ["missing:e:0"],
            },
        )
        assert rejected.is_error and "cooling down" in str(rejected.content)
        after, _ = Database(root).load(group_id)
        assert after.entries == before.entries and after.rounds == before.rounds
        settled_retry = await client.call_tool(
            "run_round",
            {"group_id": group_id, "retry_seats": ["a"]},
        )
        assert settled_retry.is_error and "only a running parallel round" in str(
            settled_retry.content
        )


@pytest.mark.asyncio
async def test_cooldown_only_blocks_selected_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch)
    root = tmp_path / "data"
    provider_health.record(root, "claude", "auth", "a")
    async with Client(mcp) as client:
        args = {
            "provider": "claude",
            "prompt": "finish",
            "cwd": str(tmp_path),
            "provider_options": {"model": "a"},
        }
        blocked = await client.call_tool("start_agent", dispatch_args(args))
        assert blocked.is_error and "model a" in str(blocked.content)
        args["provider_options"] = {"model": "b"}
        started = await client.call_tool("start_agent", dispatch_args(args))
        assert not started.is_error
        assert ("claude", None, "a") in provider_health.active(root)
        cleared = await client.call_tool(
            "clear_provider_cooldown", {"provider": "claude", "model": "a"}
        )
        assert not cleared.is_error and provider_health.active(root) == {}


@pytest.mark.asyncio
async def test_quota_blocker_points_to_resuming_with_another_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.provider_health import QUOTA_RESUME_HINT

    _install_fake_claude(tmp_path, monkeypatch)
    async with Client(mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "quota blocker"}],
                "cwd": str(tmp_path),
            },
        )
        invocation_id = _payload(started.structured_content)["invocation_id"]
        async with asyncio.timeout(10):
            payload = _first(await client.call_tool("wait", {"ids": [invocation_id]}))
        assert payload["reason"] == "execution_blocked"
        error = _payload(payload["error"])
        assert error["code"] == "insufficient_quota"
        assert QUOTA_RESUME_HINT in str(error["message"])
        await client.call_tool("cancel", {"id": invocation_id})


@pytest.mark.asyncio
async def test_resume_with_explicit_model_leaves_a_cooling_seat_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    root = tmp_path / "data"
    root.mkdir()
    (root / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {
                        "allowed_models": ["seat-main", "seat-other"],
                        "models": {
                            "seat-main": {},
                            "seat-other": {"effort": "high"},
                            "seat-blocked": {},
                        },
                    }
                },
                "modes": {},
            }
        )
    )
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "worker": {
                "easy": {"provider": "claude", "model": "seat-main"},
                "hard": {"provider": "claude", "model": "seat-main"},
            },
        },
    )
    async with Client(mcp) as client:
        first = await _start_and_wait(client, cwd=str(tmp_path), seat="worker-easy")
        assert first["model"] == "seat-main"
        provider_health.record(root, "claude", "quota", "seat-main")
        # 续接被冷却拒绝时，提示指向同 CLI 换模型并列出同 CLI 可用替代模型，而非跨 CLI replacement。
        rejected = await client.call_tool(
            "start_agent", {"tasks": [{"prompt": "next", "session_id": "session-e2e"}]}
        )
        text = str(rejected.content)
        assert rejected.is_error and "resume the same session_id" in text
        assert "Same-CLI alternatives: seat-other (effort=high)" in text
        assert "seat-blocked" not in text
        assert "replacement" not in text
        # CLI 停用或 allowed_models 清空时不推荐任何同 CLI 备选。
        saved_members = (root / "members.json").read_text()
        (root / "members.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "clis": {"claude": {"models": {"seat-main": {}, "seat-other": {}}}},
                    "modes": {"task": {}, "discussion": {}},
                }
            )
        )
        assert provider_health.same_cli_alternatives(root, "claude", None, "seat-main") == []
        (root / "members.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "clis": {
                        "claude": {
                            "allowed_models": [],
                            "models": {"seat-main": {}, "seat-other": {}},
                        }
                    },
                    "modes": {},
                }
            )
        )
        assert provider_health.same_cli_alternatives(root, "claude", None, "seat-main") == []
        (root / "members.json").write_text(saved_members)
        # 显式换模型后，同一工位后续不传 model 的续接记住该显式模型（ADR-0151 §4）。
        switched = await _start_and_wait(
            client, session_id="session-e2e", provider_options={"model": "seat-other"}
        )
        assert switched["model"] == "seat-other"
        assert "defaults_applied" not in switched
        kept = await _start_and_wait(client, session_id="session-e2e")
        assert kept["model"] == "seat-other"
        assert kept["defaults_applied"] == ["effort (session_id history)"]
        # 显式切换到另一个工位时，新工位模型生效（不再延续旧的显式覆盖）。
        switched_seat = await client.call_tool(
            "start_agent",
            {"tasks": [{"prompt": "again", "session_id": "session-e2e", "seat": "worker-hard"}]},
        )
        assert switched_seat.is_error and "seat-main" in str(switched_seat.content)


@pytest.mark.asyncio
async def test_unmodelled_failure_blocks_followup_even_when_cli_reports_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch)
    executable = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "print(json.dumps({'type': 'assistant', 'message': {'model': 'reported', 'content': []}}))\n"
        "print(json.dumps({'type': 'result', 'is_error': True, 'errors': ['not logged in']}))\n"
    )
    executable.chmod(0o755)
    root = tmp_path / "data"
    args = {"provider": "claude", "prompt": "work", "cwd": str(tmp_path)}
    async with Client(mcp) as client:
        started = await client.call_tool("start_agent", dispatch_args(args))
        assert not started.is_error
        invocation_id = _payload(started.structured_content)["invocation_id"]
        await client.call_tool("wait", {"ids": [invocation_id]})
        assert set(provider_health.active(root)) == {("claude", None, None)}
        blocked = await client.call_tool("start_agent", dispatch_args(args))
        assert blocked.is_error and "cooling down" in str(blocked.content)
        cleared = await client.call_tool(
            "clear_provider_cooldown", {"provider": "claude", "model": "reported"}
        )
        assert not cleared.is_error and provider_health.active(root) == {}


@pytest.mark.asyncio
async def test_named_account_runs_apart_with_its_own_home_cooldown_and_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health

    root = tmp_path / "data"
    root.mkdir()
    homes = {"work": tmp_path / "work-home", "a2": tmp_path / "personal-home"}
    (root / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": name,
                        "provider": "claude",
                        "label": label,
                        "dir": str(home),
                        "managed": True,
                        **({"kind": "clean"} if name == "a2" else {}),
                    }
                    for (name, home), label in zip(homes.items(), ("工作", "个人"), strict=True)
                ],
            }
        )
    )
    write_fake_cli(
        tmp_path,
        "claude",
        "import json, os, sys\n"
        "prompt = sys.stdin.read()\n"
        "if prompt.startswith('login\\n'):\n"
        "    print(json.dumps({'type': 'result', 'is_error': True, 'errors': ['not logged in']}))\n"
        "else:\n"
        "    seen = {k: os.environ.get(k) for k in ('CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_MESSAGING_TOKEN')}\n"
        "    session = 'session-' + os.path.basename(seen['CLAUDE_CONFIG_DIR'])\n"
        "    print(json.dumps({'type': 'result', 'result': json.dumps(seen), 'session_id': session}))\n",
    )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "boss-home"))
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_TOKEN", "boss-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key-in-env")

    async def run(
        client: Client, **arguments: object
    ) -> tuple[dict[str, object], dict[str, object]]:
        arguments = {"provider": "claude", "prompt": "ok", "cwd": str(tmp_path), **arguments}
        started = await client.call_tool("start_agent", dispatch_args(arguments))
        assert not started.is_error, started.content
        receipt = _payload(started.structured_content)
        update = _first(
            await client.call_tool("wait", {"detail": "full", "ids": [receipt["invocation_id"]]})
        )
        return receipt, update

    async def refused(client: Client, **arguments: object) -> str:
        result = await client.call_tool(
            "start_agent",
            dispatch_args(
                {"provider": "claude", "prompt": "ok", "cwd": str(tmp_path), **arguments}
            ),
        )
        assert result.is_error
        return str(result.content)

    async with Client(mcp) as client:
        receipt, update = await run(client, account="work")
        assert receipt["account"] == "work"
        # An API key in the environment stays (ADR-0058) and the receipt says it may win; the
        # default account's dispatch is unchanged.
        warnings = " ".join(cast(list[str], receipt["warnings"]))
        assert "ANTHROPIC_API_KEY" in warnings and "key-in-env" not in warnings
        # The account's directory reaches the child, the boss's session variables do not, and
        # this process's own environment stays as it was.
        seen = json.loads(str(update["output"]))
        assert seen == {
            "CLAUDE_CONFIG_DIR": str(homes["work"]),
            "CLAUDE_CODE_MESSAGING_TOKEN": None,
        }
        assert os.environ["CLAUDE_CONFIG_DIR"] == str(tmp_path / "boss-home")
        assert "（工作）" in str(_payload(update["identity"])["handle"])
        # The default account takes the inherited directory untouched, and shows no account.
        receipt, update = await run(client)
        assert "account" not in receipt and "warnings" not in receipt
        assert json.loads(str(update["output"]))["CLAUDE_CONFIG_DIR"] == str(tmp_path / "boss-home")

        # A thread keeps its account: the session lives in that account's directory.
        resumed_receipt, resumed = await run(client, prompt="again", session_id="session-work-home")
        assert resumed_receipt["account"] == "work"
        assert json.loads(str(resumed["output"]))["CLAUDE_CONFIG_DIR"] == str(homes["work"])
        # The default receipt names no account or CLI: session_id alone brings both back.
        waited = await client.call_tool("wait", {"ids": [resumed_receipt["invocation_id"]]})
        plain = _first(waited)
        assert not {"provider", "account", "bot", "swarm_role"} & plain.keys()
        by_receipt = await client.call_tool(
            "start_agent", {"tasks": [{"prompt": "more", "session_id": plain["session_id"]}]}
        )
        assert not by_receipt.is_error, by_receipt.content
        again = _payload(by_receipt.structured_content)
        assert (again["provider"], again["account"]) == ("claude", "work")
        await client.call_tool("wait", {"ids": [again["invocation_id"]]})
        assert "cannot be resumed as account 'a2'" in await refused(
            client, prompt="again", session_id="session-work-home", account="a2"
        )
        ghost = await refused(client, account="ghost")
        assert "not registered for claude in accounts.json; registered: work, a2." in ghost
        assert "omit account" not in ghost
        assert "not registered for codex" in await refused(client, provider="codex", account="work")

        # A failed login cools only that account, whatever model it asked for.
        _, clean_result = await run(client, account="a2")
        assert json.loads(str(clean_result["output"]))["CLAUDE_CONFIG_DIR"] == str(homes["a2"])
        await run(client, account="a2", prompt="login")
        assert set(provider_health.active(root)) == {("claude", "a2", None)}
        assert "account a2" in await refused(client, account="a2")
        await run(client, account="work")
        cleared = await client.call_tool("clear_provider_cooldown", {"provider": "claude"})
        assert not cleared.is_error and ("claude", "a2", None) in provider_health.active(root)
        cleared = await client.call_tool(
            "clear_provider_cooldown", {"provider": "claude", "account": "a2"}
        )
        assert not cleared.is_error and provider_health.active(root) == {}
        # A meeting seat keeps its account for the whole meeting and runs in its directory.
        opened = await client.call_tool(
            "run_round",
            {
                "title": "Accounts",
                "cwd": str(tmp_path),
                "members": [
                    {"id": "a", "provider": "claude", "account": "work"},
                    {"id": "b", "provider": "claude"},
                ],
                "seats": ["a"],
                "prompt": "compare",
            },
        )
        assert not opened.is_error, opened.content
        content = _payload(opened.structured_content)
        members = cast(list[dict[str, object]], content["members"])
        assert [m.get("account") for m in members] == ["work", None]
        assert "（工作）" in str(_payload(members[0]["identity"])["handle"])
        assert "（" not in str(_payload(members[1]["identity"])["handle"])
        round_id = _payload(content["round"])["round_id"]
        async with asyncio.timeout(10):
            while (waited := _first(await client.call_tool("wait", {"ids": [round_id]}), "rounds"))[
                "status"
            ] == "running":
                pass
        seat = cast(list[dict[str, object]], waited["seats"])[0]
        assert json.loads(str(seat["output"]))["CLAUDE_CONFIG_DIR"] == str(homes["work"])
        rejected = await client.call_tool(
            "run_round",
            {
                "title": "Bad",
                "cwd": str(tmp_path),
                "members": [
                    {"id": "a", "provider": "codex", "account": "work"},
                    {"id": "b", "provider": "claude"},
                ],
            },
        )
        assert rejected.is_error and "not registered for codex" in str(rejected.content)
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert "accounts" not in listed
        claude_listed = _payload(
            (await client.call_tool("list_members", {"provider": "claude"})).structured_content
        )
        assert claude_listed["accounts"] == [
            {"id": "work", "label": "工作"},
            {"id": "a2", "label": "个人", "kind": "clean"},
        ]


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    git = [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
    ]
    subprocess.run([*git, "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    (repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    sub = repo / "packages" / "app"
    sub.mkdir(parents=True)
    (sub / "index.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run([*git, "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.mark.asyncio
async def test_read_git_warning_reaches_wait_and_write_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    write_fake_cli(
        tmp_path,
        "claude",
        "import json, pathlib, sys\n"
        "sys.stdin.buffer.read()\n"
        "with pathlib.Path('change').open('a') as f: f.write('x')\n"
        "print(json.dumps({'type':'result','result':'ok','session_id':'read-write',"
        "'num_turns':1,'is_error':False}))\n",
    )
    async with Client(mcp) as client:
        for access in ("read", "write"):
            args = dispatch_args(
                {
                    "cwd": str(repo),
                    "provider": "claude",
                    "prompt": "check",
                    "access": access,
                    **({"session_id": "read-write"} if access == "write" else {}),
                }
            )
            started = _payload((await client.call_tool("start_agent", args)).structured_content)
            result = _first(await client.call_tool("wait", {"ids": [started["invocation_id"]]}))
            assert result["status"] == "succeeded"
            assert ("'change'" in str(result.get("warnings"))) is (access == "read")
    assert (repo / "change").read_text() == "xx"


@pytest.mark.asyncio
async def test_host_cli_exclusion_reaches_only_the_hosts_own_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    boss_home = tmp_path / "boss-home"
    (root / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": id_,
                        "provider": "claude",
                        "label": id_,
                        "dir": str(home),
                        "managed": True,
                    }
                    for id_, home in (("work", tmp_path / "work-home"), ("boss", boss_home))
                ],
            }
        )
    )
    write_fake_cli(
        tmp_path,
        "claude",
        "import json\nprint(json.dumps({'type': 'result', 'result': 'ran', 'session_id': 's'}))\n",
    )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(boss_home))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "parent"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))

    async def start(client: Client, **arguments: object) -> CallToolResult:
        return await client.call_tool(
            "start_agent",
            dispatch_args(
                {"provider": "claude", "prompt": "ok", "cwd": str(tmp_path), **arguments}
            ),
        )

    async with Client(mcp) as client:
        other = await start(client, account="work")
        assert not other.is_error, other.content
        # The host's own CLI as its own account, named or default, stays excluded.
        for own in ({}, {"account": "boss"}):
            blocked = await start(client, **own)
            assert blocked.is_error and "excluded by this host" in str(blocked.content)


@pytest.mark.asyncio
async def test_mcp_isolated_task_lifecycle_receipts_and_release_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    base_oid = _init_git_repo(tmp_path / "repo")
    repo = tmp_path / "repo"
    subdir = repo / "packages" / "app"
    (subdir / "dirty.txt").write_text("local draft\n", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, os, pathlib, sys, time\n"
        "prompt = sys.stdin.read()\n"
        "if 'HOLD_OPEN' in prompt:\n"
        "    time.sleep(30)\n"
        "if 'WRITE_FILES' in prompt:\n"
        "    pathlib.Path('created.py').write_text('y = 2\\n', encoding='utf-8')\n"
        "    pathlib.Path('cache.ignored').write_text('tmp\\n', encoding='utf-8')\n"
        "print(json.dumps({'type': 'result', 'result': json.dumps({'cwd': os.getcwd(), "
        "'prompt': prompt}), 'session_id': 'iso-sess', 'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    async with Client(mcp) as client:
        plain = await _start_and_wait(
            client, provider="claude", cwd=str(subdir), manager_session_id="chat-1"
        )
        assert "isolation" not in plain and "unreleased_isolation_count" not in plain

        both = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "provider": "claude",
                        "prompt": "reject",
                        "session_id": "iso-sess",
                        "isolation": {},
                    }
                ],
                "cwd": str(subdir),
                "manager_session_id": "chat-1",
            },
        )
        assert both.is_error and "cannot be combined" in str(both.content)
        assert not (repo / ".agentnave-worktrees").exists()

        running = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "provider": "claude",
                                "prompt": "HOLD_OPEN",
                                "isolation": {},
                            }
                        ],
                        "cwd": str(subdir),
                        "manager_session_id": "chat-1",
                    },
                )
            ).structured_content
        )
        iso = _payload(running["isolation"])
        wt_id = str(iso["id"])
        wt_path = Path(str(iso["path"]))
        assert iso["cwd"] == str((wt_path / "packages" / "app").resolve())
        assert iso["branch"] == f"agentnave/{wt_id}" and iso["base_oid"] == base_oid
        assert running["unreleased_isolation_count"] == 1
        assert "defaults_applied" not in running
        warnings_text = " ".join(cast(list[str], running["warnings"]))
        assert "Uncommitted changes" in warnings_text

        # Explicit non-HEAD ref skips the redundant dirty-worktree warning.
        clean_ref = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check-ref",
                                "provider": "claude",
                                "prompt": "ok",
                                "access": "read",
                                "isolation": {"ref": "main"},
                            }
                        ],
                        "cwd": str(subdir),
                        "manager_session_id": "chat-ref",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        assert "Uncommitted changes" not in " ".join(cast(list[str], clean_ref.get("warnings", [])))

        listed_busy = _payload(
            (
                await client.call_tool(
                    "isolated_dirs", {"action": "list", "manager_session_id": "chat-1"}
                )
            ).structured_content
        )
        items = cast(list[dict[str, object]], listed_busy["items"])
        assert len(items) == 1 and items[0]["id"] == wt_id and items[0]["in_use"] is True
        blocked = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {"action": "release", "id": wt_id, "manager_session_id": "chat-1"},
                )
            ).structured_content
        )
        assert blocked["status"] == "blocked"

        cancelled = _payload(
            _payload(
                (
                    await client.call_tool("cancel", {"id": running["invocation_id"]})
                ).structured_content
            )["invocation"]
        )
        cancel_iso = _payload(cancelled["isolation"])
        assert (
            cancel_iso["summary_status"] == "complete"
            and cancel_iso["task_changed_files"] == []
            and cancel_iso["uncommitted"] is False
        )

        # Claim existing isolated cwd without passing isolation; write dirty + ignored files.
        second = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "provider": "claude",
                                "prompt": "WRITE_FILES original body",
                            }
                        ],
                        "cwd": str(iso["cwd"]),
                        "manager_session_id": "chat-1",
                    },
                )
            ).structured_content
        )
        assert _payload(second["isolation"])["id"] == wt_id
        assert second["unreleased_isolation_count"] == 1
        done = _first(
            await client.call_tool("wait", {"detail": "full", "ids": [second["invocation_id"]]})
        )
        seen = json.loads(str(done["output"]))
        assert Path(seen["cwd"]).resolve() == Path(str(iso["cwd"])).resolve()
        assert (
            "If the task asks to change a file under the main checkout, change the "
            "corresponding path in this worktree instead."
        ) in seen["prompt"]
        done_iso = _payload(done["isolation"])
        assert done_iso["summary_status"] == "complete" and done_iso["uncommitted"] is True

        saved = _payload(
            (
                await client.call_tool(
                    "read_conversation", {"conversation_id": second["conversation_id"]}
                )
            ).structured_content
        )
        saved_task = cast(list[dict[str, object]], saved["tasks"])[-1]
        assert saved_task["prompt"] == "WRITE_FILES original body"
        assert saved_task["isolation_id"] == wt_id
        assert saved_task["isolation_path"] == str(wt_path)
        assert saved_task["isolation_branch"] == f"agentnave/{wt_id}"

        rel = _payload(
            (
                await client.call_tool(
                    "handoff",
                    {"release": True, "note": "check wt", "manager_session_id": "chat-1"},
                )
            ).structured_content
        )
        claimed = _payload(
            (
                await client.call_tool(
                    "handoff",
                    {"workspace_id": rel["workspace_id"], "manager_session_id": "chat-2"},
                )
            ).structured_content
        )
        claimed_dirs = cast(list[dict[str, object]], claimed["isolated_dirs"])
        assert [d["id"] for d in claimed_dirs] == [wt_id]

        bad_list = await client.call_tool(
            "isolated_dirs", {"action": "list", "id": wt_id, "manager_session_id": "chat-2"}
        )
        assert bad_list.is_error
        bad_rel = await client.call_tool(
            "isolated_dirs", {"action": "release", "manager_session_id": "chat-2"}
        )
        assert bad_rel.is_error

        confirm_req = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {"action": "release", "id": wt_id, "manager_session_id": "chat-2"},
                )
            ).structured_content
        )
        assert confirm_req["status"] == "confirmation_required"
        assert confirm_req["uncommitted"] is True and confirm_req["confirmation"]
        assert (wt_path / "packages" / "app" / "cache.ignored").is_file()

        deleted = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {
                        "action": "release",
                        "id": wt_id,
                        "confirmation": confirm_req["confirmation"],
                        "manager_session_id": "chat-2",
                    },
                )
            ).structured_content
        )
        assert deleted["status"] == "deleted" and not wt_path.exists()
        after = _payload(
            (
                await client.call_tool(
                    "isolated_dirs", {"action": "list", "manager_session_id": "chat-2"}
                )
            ).structured_content
        )
        assert after["items"] == []


@pytest.mark.asyncio
async def test_mcp_isolated_dirs_lists_a_repo_and_releases_other_workspaces_with_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init_git_repo(tmp_path / "repo")
    repo = tmp_path / "repo"
    _install_fake_claude(tmp_path, monkeypatch)

    async with Client(mcp) as client:
        started = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "provider": "claude",
                                "prompt": "sleep",
                                "isolation": {},
                            }
                        ],
                        "cwd": str(repo),
                        "manager_session_id": "chat-old",
                    },
                )
            ).structured_content
        )
        wt_id = str(_payload(started["isolation"])["id"])
        await client.call_tool("cancel", {"id": started["invocation_id"]})
        cancelled = _first(await client.call_tool("wait", {"ids": [started["invocation_id"]]}))
        assert cancelled["status"] == "cancelled"

        own = _payload(
            (
                await client.call_tool(
                    "isolated_dirs", {"action": "list", "manager_session_id": "chat-new"}
                )
            ).structured_content
        )
        assert own["items"] == []
        everywhere = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {"action": "list", "cwd": str(repo), "manager_session_id": "chat-new"},
                )
            ).structured_content
        )
        items = cast(list[dict[str, object]], everywhere["items"])
        assert [(item["id"], item["own_workspace"]) for item in items] == [(wt_id, False)]

        relative = await client.call_tool(
            "isolated_dirs",
            {"action": "list", "cwd": "repo", "manager_session_id": "chat-new"},
        )
        assert relative.is_error
        release_with_cwd = await client.call_tool(
            "isolated_dirs",
            {"action": "release", "id": wt_id, "cwd": str(repo), "manager_session_id": "chat-new"},
        )
        assert release_with_cwd.is_error

        first = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {"action": "release", "id": wt_id, "manager_session_id": "chat-new"},
                )
            ).structured_content
        )
        assert first["status"] == "confirmation_required" and first["confirmation"]
        assert first["uncommitted"] is False
        done = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {
                        "action": "release",
                        "id": wt_id,
                        "confirmation": first["confirmation"],
                        "manager_session_id": "chat-new",
                    },
                )
            ).structured_content
        )
        assert done["status"] == "deleted"


@pytest.mark.asyncio
async def test_mcp_auto_release_wait_true_and_session_id_in_place_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    sub = repo / "packages" / "app"
    (repo / ".worktreeinclude").write_text("*.ignored\n", encoding="utf-8")
    (repo / "keep.ignored").write_text("from-source\n", encoding="utf-8")
    git = [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
    ]
    subprocess.run([*git, "add", ".worktreeinclude"], cwd=repo, check=True, capture_output=True)
    subprocess.run([*git, "commit", "-m", "add include"], cwd=repo, check=True, capture_output=True)
    base_oid = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, os, pathlib, sys\n"
        "prompt = sys.stdin.read()\n"
        "if 'TURN_TWO_WRITE' in prompt:\n"
        "    pathlib.Path('feature.py').write_text('built = True\\n', encoding='utf-8')\n"
        "else:\n"
        "    pathlib.Path('scratch.ignored').write_text('drop\\n', encoding='utf-8')\n"
        "print(json.dumps({'type': 'result', 'result': json.dumps({'cwd': os.getcwd()}), "
        "'session_id': 'sess-auto-rel', 'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    async with Client(mcp) as client:
        # Turn 1: access=read + isolation={} + wait=True -> untouched -> auto-released, count omitted.
        turn1 = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "provider": "claude",
                                "prompt": "TURN_ONE_READ",
                                "access": "read",
                                "isolation": {},
                            }
                        ],
                        "cwd": str(sub),
                        "wait": True,
                        "manager_session_id": "boss-auto",
                    },
                )
            ).structured_content
        )
        assert "unreleased_isolation_count" not in turn1
        iso1 = _payload(turn1["isolation"])
        wt_id = str(iso1["id"])
        wt_path = Path(str(iso1["path"]))
        exec_cwd = Path(str(iso1["cwd"]))
        wait1 = cast(list[dict[str, object]], _payload(turn1["wait"])["updates"])[0]
        assert wait1["status"] == "succeeded"
        assert "isolation" not in wait1 and "warnings" not in wait1
        end_iso1 = _payload(
            _first(
                await client.call_tool("wait", {"ids": [turn1["invocation_id"]], "detail": "full"})
            )["isolation"]
        )
        assert end_iso1["auto_released"] is True
        assert end_iso1["summary_status"] == "complete"
        assert end_iso1["head_oid"] == base_oid
        assert not wt_path.exists()
        assert (
            f"agentnave/{wt_id}"
            not in subprocess.run(
                ["git", "for-each-ref", "--format=%(refname:short)", "refs/heads/"],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )
        listed1 = _payload(
            (
                await client.call_tool(
                    "isolated_dirs", {"action": "list", "manager_session_id": "boss-auto"}
                )
            ).structured_content
        )
        assert listed1["items"] == []

        # Turn 2: resume same session_id with access=write -> rebuilt at identical path/id/branch/cwd.
        turn2 = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "provider": "claude",
                                "prompt": "TURN_TWO_WRITE",
                                "session_id": "sess-auto-rel",
                                "access": "write",
                            }
                        ],
                        "wait": True,
                        "manager_session_id": "boss-auto",
                    },
                )
            ).structured_content
        )
        assert turn2["unreleased_isolation_count"] == 1
        iso2 = _payload(turn2["isolation"])
        assert iso2["id"] == wt_id
        assert Path(str(iso2["path"])) == wt_path
        assert Path(str(iso2["cwd"])) == exec_cwd
        assert iso2["branch"] == f"agentnave/{wt_id}"
        assert iso2["base_oid"] == base_oid
        assert wt_path.is_dir()
        assert (wt_path / "keep.ignored").read_text(encoding="utf-8") == "from-source\n"

        wait2 = cast(list[dict[str, object]], _payload(turn2["wait"])["updates"])[0]
        assert wait2["status"] == "succeeded"
        seen2 = json.loads(str(wait2["output"]))
        assert Path(seen2["cwd"]).resolve() == exec_cwd.resolve()
        assert "isolation" not in wait2 and "uncommitted changes remain in the directory" in str(
            wait2["warnings"]
        )
        end_iso2 = _payload(
            _first(
                await client.call_tool("wait", {"ids": [turn2["invocation_id"]], "detail": "full"})
            )["isolation"]
        )
        assert "auto_released" not in end_iso2
        assert end_iso2["uncommitted"] is True

        # Turn 3: after explicit release, resuming the session_id refuses rebuild cleanly.
        confirm_req = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {"action": "release", "id": wt_id, "manager_session_id": "boss-auto"},
                )
            ).structured_content
        )
        deleted = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {
                        "action": "release",
                        "id": wt_id,
                        "confirmation": confirm_req["confirmation"],
                        "manager_session_id": "boss-auto",
                    },
                )
            ).structured_content
        )
        assert deleted["status"] == "deleted"
        after_manual = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"provider": "claude", "prompt": "TURN_THREE", "session_id": "sess-auto-rel"}
                ],
                "manager_session_id": "boss-auto",
            },
        )
        assert after_manual.is_error and "not auto-released" in str(after_manual.content)


@pytest.mark.asyncio
async def test_mcp_collapsed_isolated_dir_list_resume_and_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".worktreeinclude").write_text("*.ignored\n", encoding="utf-8")
    (repo / "keep.ignored").write_text("from-main\n", encoding="utf-8")
    (repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    git = [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
    ]
    subprocess.run(
        [*git, "add", ".gitignore", ".worktreeinclude"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run([*git, "commit", "-m", "ignore"], cwd=repo, check=True, capture_output=True)

    data_dir = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, os, pathlib, subprocess, sys\n"
        "prompt = sys.stdin.read()\n"
        "if 'TURN_ONE' in prompt:\n"
        "    pathlib.Path('feature.py').write_text('v = 1\\n', encoding='utf-8')\n"
        "    subprocess.run(['git', 'add', 'feature.py'], check=True)\n"
        "    subprocess.run(['git', '-c', 'user.name=T', '-c', 'user.email=t@e.com', "
        "'-c', 'commit.gpgsign=false', 'commit', '-m', 'work'], check=True)\n"
        "print(json.dumps({'type': 'result', 'result': json.dumps({'cwd': os.getcwd(), "
        "'has_feature': pathlib.Path('feature.py').exists(), "
        "'ignored': pathlib.Path('keep.ignored').read_text(encoding='utf-8')}), "
        "'session_id': 'sess-collapsed', 'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    async with Client(mcp) as client:
        turn1 = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "provider": "claude",
                                "prompt": "TURN_ONE",
                                "access": "write",
                                "isolation": {},
                            }
                        ],
                        "cwd": str(repo),
                        "wait": True,
                        "manager_session_id": "boss-col",
                    },
                )
            ).structured_content
        )
        iso1 = _payload(turn1["isolation"])
        wt_id = str(iso1["id"])
        wt_path = Path(str(iso1["path"]))

        # Simulate tray collapsing the directory while keeping branch + registration.
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(wt_path)],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        with sqlite3.connect(data_dir / "worktrees.db") as db:
            db.execute(
                "UPDATE isolated_dirs SET state = 'collapsed', phase = 'collapsed', "
                "worktree_git_dir = NULL WHERE id = ?",
                (wt_id,),
            )

        listed = _payload(
            (
                await client.call_tool(
                    "isolated_dirs", {"action": "list", "manager_session_id": "boss-col"}
                )
            ).structured_content
        )
        assert len(listed["items"]) == 1  # type: ignore[arg-type]
        item = _payload(listed["items"][0])  # type: ignore[index]
        assert item["id"] == wt_id
        assert item["state"] == "collapsed"
        assert item["in_use"] is False

        # Resuming the thread rebuilds in place from the branch tip and copies .worktreeinclude.
        turn2 = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "provider": "claude",
                                "prompt": "TURN_TWO",
                                "session_id": "sess-collapsed",
                                "access": "write",
                            }
                        ],
                        "wait": True,
                        "manager_session_id": "boss-col",
                    },
                )
            ).structured_content
        )
        assert turn2["unreleased_isolation_count"] == 1
        wait2 = cast(list[dict[str, object]], _payload(turn2["wait"])["updates"])[0]
        assert wait2["status"] == "succeeded"
        seen2 = json.loads(str(wait2["output"]))
        assert Path(seen2["cwd"]).resolve() == wt_path.resolve()
        assert seen2["has_feature"] is True
        assert seen2["ignored"] == "from-main\n"

        # Collapse again, then release via isolated_dirs (confirmation flow -> deleted).
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(wt_path)],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        with sqlite3.connect(data_dir / "worktrees.db") as db:
            db.execute(
                "UPDATE isolated_dirs SET state = 'collapsed', phase = 'collapsed', "
                "worktree_git_dir = NULL WHERE id = ?",
                (wt_id,),
            )
        confirm = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {"action": "release", "id": wt_id, "manager_session_id": "boss-col"},
                )
            ).structured_content
        )
        assert confirm["status"] == "confirmation_required"
        assert confirm["unique_commits"] is True
        released = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {
                        "action": "release",
                        "id": wt_id,
                        "confirmation": confirm["confirmation"],
                        "manager_session_id": "boss-col",
                    },
                )
            ).structured_content
        )
        assert released["status"] == "deleted"


@pytest.mark.asyncio
async def test_creating_an_isolated_directory_does_not_block_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from agentnave.isolated import IsolatedDirs

    _init_git_repo(tmp_path / "repo")
    _install_fake_claude(tmp_path, monkeypatch)
    original = IsolatedDirs.create

    def slow_create(self: IsolatedDirs, *args: object, **kwargs: object):  # noqa: ANN202
        time.sleep(0.5)
        return original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(IsolatedDirs, "create", slow_create)
    ticks = 0
    stop = asyncio.Event()

    async def ticker() -> None:
        nonlocal ticks
        while not stop.is_set():
            await asyncio.sleep(0.02)
            ticks += 1

    async with Client(mcp) as client:
        tick_task = asyncio.create_task(ticker())
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": "ok", "isolation": {}}],
                "cwd": str(tmp_path / "repo"),
                "manager_session_id": "chat-1",
            },
        )
        stop.set()
        await tick_task
        assert not result.is_error
    assert ticks >= 10


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
@pytest.mark.asyncio
async def test_resume_refuses_an_auto_released_path_replaced_by_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    repo = _light_repo(tmp_path / "repo")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, pathlib, sys\n"
        "if 'TURN_TWO' in sys.stdin.read():\n"
        "    pathlib.Path('ran-here').write_text('x', encoding='utf-8')\n"
        "print(json.dumps({'type': 'result', 'result': 'ok', 'session_id': 'sess-link', "
        "'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    boss = {"provider": "claude", "manager_session_id": "boss-link"}
    async with Client(mcp) as client:
        first = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    dispatch_args(
                        {
                            **boss,
                            "prompt": "look",
                            "cwd": str(repo),
                            "access": "read",
                            "isolation": {},
                            "wait": True,
                        }
                    ),
                )
            ).structured_content
        )
        wt_path = Path(str(_payload(first["isolation"])["path"]))
        assert not wt_path.exists()  # untouched, so auto-released
        # The released path now leads to an ordinary directory outside any isolated one.
        wt_path.symlink_to(elsewhere, target_is_directory=True)
        resumed = await client.call_tool(
            "start_agent",
            dispatch_args({**boss, "prompt": "TURN_TWO", "session_id": "sess-link", "wait": True}),
        )
        assert resumed.is_error and "no longer isolated directory" in str(resumed.content)
        assert not (elsewhere / "ran-here").exists()


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
@pytest.mark.asyncio
async def test_resume_refuses_a_kept_subdirectory_replaced_by_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    repo = _light_repo(tmp_path / "repo")
    (repo / "sub").mkdir()
    (repo / "sub" / "f").write_text("x\n", encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "add", "sub"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "sub"], cwd=repo, check=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, pathlib, sys\n"
        "if 'TURN_TWO' in sys.stdin.read():\n"
        "    pathlib.Path('ran-here').write_text('x', encoding='utf-8')\n"
        "print(json.dumps({'type': 'result', 'result': 'ok', 'session_id': 'sess-sub', "
        "'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    boss = {"provider": "claude", "manager_session_id": "boss-sub"}
    async with Client(mcp) as client:
        first = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    dispatch_args(
                        {
                            **boss,
                            "prompt": "look",
                            "cwd": str(repo / "sub"),
                            "access": "write",
                            "isolation": {},
                            "wait": True,
                        }
                    ),
                )
            ).structured_content
        )
        moved = Path(str(_payload(first["isolation"])["path"])) / "sub"
        assert moved.is_dir()  # a write task's directory is kept
        # The thread's own subdirectory now leads outside the isolated directory.
        (moved / "f").unlink()
        moved.rmdir()
        moved.symlink_to(elsewhere, target_is_directory=True)
        resumed = await client.call_tool(
            "start_agent",
            dispatch_args({**boss, "prompt": "TURN_TWO", "session_id": "sess-sub", "wait": True}),
        )
        assert resumed.is_error and "replaced by a link" in str(resumed.content)
        assert not (elsewhere / "ran-here").exists()


def _own_seat(seat_id: str, provider: str, access: str, **extra: object) -> dict[str, object]:
    return {
        "id": seat_id,
        "kind": "custom",
        "role": f"role {seat_id}",
        "description": f"role {seat_id}",
        "provider": provider,
        "model": f"model-{seat_id}",
        "access": access,
        "difficulty": "medium",
        **extra,
    }


def _write_own_seats(seats: list[dict[str, object]], **extra: object) -> None:
    """Write independent host settings, cards and optional decision target."""
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    preset = extra.pop("preset", "split")
    (root / "orchestration.json").write_text(json.dumps({"version": 1, "preset": preset}))
    target = {key: extra.pop(key) for key in list(extra) if key.startswith("decision_")}
    if target:
        (root / "decision-model.json").write_text(json.dumps({"version": 1, **target}))
    document = {
        "version": 1,
        "picker": "decision",
        "enabled_roles": [r.group for r in role_catalog()],
        "seats": seats,
        **extra,
    }
    (root / "seats.json").write_text(json.dumps(document))


def _write_decision_key(key: str = "test-key-123") -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    (root / "decision-keys.json").write_text(json.dumps({"version": 1, "keys": {"gemini": key}}))


class _FakeDecisionClient:
    """Stands in for the decision model; records what the service would have sent."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.result: ChoiceAnswer | DecisionError | None = None
        self.delay = 0.0
        self.created: list[tuple[str, tuple[object, ...], dict[str, object]]] = []
        # One task: its text and candidates, sent as the question "role".
        self.calls: list[tuple[str, dict[str, str]]] = []
        # Several tasks: the answers to give, in question order, or a failure of the whole request.
        self.answers: Sequence[ChoiceAnswer | DecisionError] | DecisionError | None = None
        self.batches: list[list[tuple[str, dict[str, str]]]] = []
        self.batch_keys: list[str] = []
        # Only the network clients are replaced: source routing, key lookup and endpoints stay real.
        for name in ("GeminiDecisionClient", "OpenAIDecisionClient", "SystemOneDecisionClient"):
            monkeypatch.setattr(decision_engine, name, functools.partial(self._create, name))

    def _create(self, name: str, *args: object, **kwargs: object) -> _FakeDecisionClient:
        self.created.append((name, args, kwargs))
        return self

    @staticmethod
    def _options(request: DecisionRequest, key: str) -> dict[str, str]:
        question = request.questions[key]
        assert isinstance(question, Choice)
        return dict(question.options)

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        assert isinstance(request.input, str)
        keys = [key for key in request.questions if key.startswith("role")]
        if keys == ["role"]:
            self.calls.append((request.input, self._options(request, "role")))
            time.sleep(self.delay)
            assert self.result is not None, "the decision model must not be called"
            if isinstance(self.result, DecisionError):
                raise self.result
            choices = [self.result]
        else:
            self.batch_keys = keys
            texts = request.input.split("\n\n[")
            self.batches.append(
                [
                    (text.split("]\n", 1)[1], self._options(request, key))
                    for key, text in zip(keys, texts, strict=True)
                ]
            )
            time.sleep(self.delay)
            assert self.answers is not None, "the decision model must not be called"
            if isinstance(self.answers, DecisionError):
                raise self.answers
            choices = self.answers
        answers: Answers = {}
        for key, choice in zip(keys, choices, strict=True):
            answers[key] = choice
            difficulty = "difficulty" + key.removeprefix("role")
            if difficulty in request.questions:
                answers[difficulty] = ScoreAnswer(2)
        return answers


@pytest.fixture
def decision(monkeypatch: pytest.MonkeyPatch) -> _FakeDecisionClient:
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"codex"}))
    return _FakeDecisionClient(monkeypatch)


async def _recommend(client: Client, task: str = "给设置页加一个开关", access: str = "write"):
    return await client.call_tool(
        "recommend_seat", {"task": task, "access": access, "manager_session_id": "boss-1"}
    )


@pytest.mark.asyncio
async def test_own_seats_stay_unpublished_and_recommend_refuses_while_off(
    decision: _FakeDecisionClient,
) -> None:
    _ = decision
    async with Client(mcp) as client:
        for inactive in (
            None,
            # Manual selection never exposes automatic recommendations.
            {"preset": "split"},
            {"preset": "parallel"},
            {"preset": "off"},
            {"preset": "meetings"},
        ):
            if inactive is not None:
                _write_own_seats([_own_seat("a", "claude", "write")], picker="boss", **inactive)
            tools = await client.list_tools(cache_mode="refresh")
            assert [tool.name for tool in tools.tools] == EXPECTED_TOOLS
            if inactive == {"preset": "meetings"}:
                refused_q = await client.call_tool(
                    "send_to_agent", {"invocation_id": "any", "mode": "queue", "message": "next"}
                )
                assert refused_q.is_error and "meetings-only" in str(refused_q.content)
                refused_c = await client.call_tool(
                    "send_to_agent", {"invocation_id": "any", "mode": "cancel_queue"}
                )
                assert refused_c.is_error and "Unknown or non-task invocation_id" in str(
                    refused_c.content
                )
            dumped = json.dumps([tool.model_dump() for tool in tools.tools])
            assert "CustomSeat" not in dumped and "recommendation" not in dumped
            start = next(tool for tool in tools.tools if tool.name == "start_agent")
            assert "task" not in start.input_schema["properties"]
            assert all("auto" not in choices for choices in _seat_enums(start.input_schema))
            args = {"prompt": "ok", "cwd": str(Path.cwd())}
            unknown = await client.call_tool(
                "start_agent", dispatch_args({**args, "task": "x", "seat": "a"})
            )
            assert unknown.is_error and "tasks.0.task: extra inputs are not permitted" in str(
                unknown.content
            )
            auto = await client.call_tool(
                "start_agent", dispatch_args({**args, "seat": "auto", "access": "write"})
            )
            assert auto.is_error and "picker=boss" in str(auto.content)
            refused = await _recommend(client)
            assert refused.is_error and str(refused.content).count("not_enabled")
        assert decision.calls == []


@pytest.mark.asyncio
async def test_own_seats_publish_dispatch_and_recommend_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    seats = [
        _own_seat("write-a", "claude", "write", effort="high"),
        _own_seat("write-b", "claude", "write", difficulty="hard"),
        # A custom writing seat.
        _own_seat(
            "s-24df5a",
            "claude",
            "write",
            role="写作",
            description="写、改、翻译给人看的文章、文案和报告。",
            difficulty="easy",
        ),
        _own_seat("read-d", "claude", "read"),
        # An image seat: write access, no difficulty, a specialty of its own.
        {
            k: v
            for k, v in _own_seat(
                "image-generator",
                "claude",
                "write",
                kind="image",
                role="漫画风格",
                description="绘制分镜",
            ).items()
            if k != "difficulty"
        },
    ]
    _write_own_seats(seats)
    _write_decision_key()
    decision.result = ChoiceAnswer(
        "custom:role write-b",
        {"custom:role write-b": 0.7, "custom:role write-a": 0.2, "custom:写作": 0.1},
        confidence=0.82,
    )
    async with Client(mcp) as client:
        tools = await client.list_tools(cache_mode="refresh")
        by_name = {tool.name: tool for tool in tools.tools}
        assert "recommend_seat" in by_name
        assert by_name["recommend_seat"].annotations is not None
        assert by_name["recommend_seat"].annotations.read_only_hint is True
        start = by_name["start_agent"].input_schema
        assert _seat_enums(start) in ([], [_REVIEW_SLOTS])
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        status = _payload(listed["orchestration"])
        custom_ids = {
            tier["id"]
            for group in cast(list[dict[str, Any]], status["custom_seats"])
            for tier in cast(dict[str, dict[str, Any]], group["seats"]).values()
        }
        assert custom_ids == {"write-a", "write-b", "read-d", "s-24df5a"}
        assert status["picker"] == "decision"
        assert "worker_writing" not in status
        comic = _payload(_payload(status["image_generation"])["image-generator"])
        assert comic["role"] == "漫画风格"
        assert "difficulty" not in comic

        result = await _recommend(client)
        assert not result.is_error, result.content
        picked = _payload(result.structured_content)
        assert picked["seat"] == "write-b" and picked["difficulty"] == "hard"
        assert picked["confidence"] == 0.82
        assert picked["decision_model_called"] is True and "native" not in picked
        assert [c["seat"] for c in cast(list[dict[str, object]], picked["candidates"])] == [
            "write-b",
            "write-a",
            "s-24df5a",
        ]
        assert [c["difficulty"] for c in cast(list[dict[str, object]], picked["candidates"])] == [
            "hard",
            "medium",
            "easy",
        ]
        assert [c["probability"] for c in cast(list[dict[str, object]], picked["candidates"])] == [
            0.7,
            0.2,
            0.1,
        ]
        # Direction options contain only role and duties.
        assert decision.created == [
            ("GeminiDecisionClient", ("test-key-123",), {"model": "gemini-decision-2"})
        ]
        (text, sent), *_ = decision.calls
        assert text == "Task:\n给设置页加一个开关\nRequired access: write"
        assert picked["provider"] == "claude"
        assert "account" not in picked
        assert [c["provider"] for c in cast(list[dict[str, object]], picked["candidates"])] == [
            "claude",
            "claude",
            "claude",
        ]
        assert sent == {
            "custom:role write-a": "role write-a",
            "custom:role write-b": "role write-b",
            "custom:role read-d": "role read-d",
            "custom:写作": "写作: 写、改、翻译给人看的文章、文案和报告。",
            "image:image-generator": "漫画风格: 绘制分镜 (image generation)",
        }
        started = await _start_and_wait(client, cwd=str(tmp_path), seat="write-b", role="加开关")
        assert started["provider"] == "claude" and started["model"] == "model-write-b"
        assert started["access"] == "write"
        assert "defaults_applied" not in started
        drawn = await _start_and_wait(client, cwd=str(tmp_path), seat="image-generator")
        assert drawn["provider"] == "claude" and drawn["model"] == "model-image-generator"
        assert drawn["access"] == "write"
        effort = await _start_and_wait(client, cwd=str(tmp_path), seat="write-a")
        assert effort["effort"] == "high"
        resumed = await _start_and_wait(client, session_id="session-e2e")
        assert resumed["model"] == "model-write-a"
        assert "defaults_applied" not in resumed

        for arguments, expected in (
            ({"seat": "nobody"}, "does not exist"),
            ({"seat": "worker-easy"}, "not configured"),
            ({"seat": "x" * 129}, "seat"),
        ):
            rejected = await client.call_tool(
                "start_agent", dispatch_args({"prompt": "ok", "cwd": str(tmp_path), **arguments})
            )
            assert rejected.is_error and expected in str(rejected.content)
        # An own seat's access is a default too: the declared one stands.
        declared = await _start_and_wait(client, cwd=str(tmp_path), seat="read-d", access="write")
        assert declared["access"] == "write"
        assert "defaults_applied" not in declared

        # The user deleted a seat the boss was about to use: no other seat takes its place.
        _write_own_seats([s for s in seats if s["id"] != "write-b"])
        gone = await client.call_tool(
            "start_agent",
            {"tasks": [{"role": "check", "prompt": "ok", "seat": "write-b"}], "cwd": str(tmp_path)},
        )
        assert gone.is_error and "does not exist" in str(gone.content)
        tools = await client.list_tools(cache_mode="refresh")
        by_name = {tool.name: tool for tool in tools.tools}
        assert "write-b" not in json.dumps(by_name["start_agent"].input_schema)


@pytest.mark.asyncio
async def test_recommendation_candidates_are_only_what_can_be_dispatched(
    decision: _FakeDecisionClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave import provider_health

    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    _write_own_seats(
        [
            _own_seat("claude-w", "claude", "write"),
            _own_seat("grok-w", "grok", "write", difficulty="easy"),
            _own_seat("pi-w", "pi", "write"),
            _own_seat("grok-r", "grok", "read", difficulty="easy"),
            _own_seat("codex-w", "codex", "write", difficulty="hard"),
        ]
    )
    _write_decision_key()
    async with Client(mcp) as client:
        # The host's own CLI is a candidate and marked native; a cooling CLI is not.
        provider_health.record(
            root, "claude", "quota", "model-claude-w", datetime.now(UTC) + timedelta(hours=1)
        )
        provider_health.record(root, "pi", "auth", None, None)
        decision.result = ChoiceAnswer(
            "custom:role codex-w", {"custom:role codex-w": 0.9, "custom:role grok-w": 0.1}, 0.9
        )
        result = _payload((await _recommend(client)).structured_content)
        assert [text for _, sent in decision.calls for text in sent] == [
            "custom:role grok-w",
            "custom:role grok-r",
            "custom:role codex-w",
        ]
        assert (
            result["seat"] == "codex-w"
            and result["difficulty"] == "hard"
            and result["native"] is True
        )
        candidates = cast(list[dict[str, object]], result["candidates"])
        assert candidates[0]["native"] is True
        assert [c["difficulty"] for c in candidates] == ["hard", "easy"]

        # Only one seat can be dispatched: it is returned and the decision model is not called.
        _write_own_seats([_own_seat("grok-r", "grok", "read", difficulty="easy")])
        decision.calls.clear()
        result = _payload((await _recommend(client, access="read")).structured_content)
        assert (
            result["seat"] == "grok-r"
            and result["difficulty"] == "easy"
            and result["decision_model_called"] is False
        )
        assert [c["difficulty"] for c in cast(list[dict[str, object]], result["candidates"])] == [
            "easy"
        ]
        assert "confidence" not in result and "not called" in str(result["note"])
        assert decision.calls == []

        # No seat can be dispatched: the reason comes back without a call.
        provider_health.record(root, "grok", "billing", None, None)
        refused = await _recommend(client, access="read")
        assert refused.is_error and "no_candidates" in str(refused.content)
        assert "grok-r" in str(refused.content) and "billing" in str(refused.content)
        unavailable = _seat_picks()[-1]
        assert unavailable["outcome"] == "unavailable" and unavailable["error"] is None
        assert unavailable["picked"] is None and unavailable["decider"] is None
        [[blocked]] = [seat["candidates"] for seat in unavailable["seats"]]
        assert blocked["status"] == "skipped" and blocked["by"] == "cooldown"
        assert "billing" in blocked["reason"] and isinstance(blocked["resets_at"], int)
        # The host's own CLI is never cooled by the others: its native seat stays alone.
        _write_own_seats([_own_seat("codex-w", "codex", "write")])
        direct = _payload((await _recommend(client)).structured_content)
        assert direct["seat"] == "codex-w" and direct["native"] is True
        assert direct["decision_model_called"] is False
        assert decision.calls == []


def _write_quota(accounts: list[dict[str, object]]) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    (root / "quota.json").write_text(json.dumps({"version": 1, "accounts": accounts}))


def _quota_account(
    provider: str,
    windows: list[dict[str, object]],
    *,
    account: str | None = None,
    checked_at: int | None = None,
    group: str | None = None,
) -> dict[str, object]:
    return {
        "provider": provider,
        "account": account,
        "checked_at": checked_at or int(time.time() * 1000),
        "groups": [{"name": group, "windows": windows}],
    }


def _full_window(resets_in: float | None, model: str | None = None) -> dict[str, object]:
    return {
        "minutes": 10080,
        "model": model,
        "used_percent": 100,
        "resets_at": None if resets_in is None else int((time.time() + resets_in) * 1000),
    }


def _seat_picks() -> list[dict[str, Any]]:
    folder = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seat-picks"
    return [
        json.loads(line)
        for path in sorted(folder.glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


@pytest.mark.asyncio
async def test_spent_quota_in_the_snapshot_skips_a_candidate_until_it_resets_or_is_cleared(
    decision: _FakeDecisionClient,
) -> None:
    _write_own_seats(
        [
            _own_seat(
                "claude-w",
                "claude",
                "write",
                fallbacks=[{"provider": "grok", "model": "backup", "effort": "low"}],
            ),
            _own_seat("pi-w", "pi", "write", difficulty="easy"),
        ]
    )
    _write_decision_key()
    decision.result = ChoiceAnswer(
        "custom:role claude-w", {"custom:role claude-w": 0.8, "custom:role pi-w": 0.2}, 0.8
    )
    async with Client(mcp) as client:
        # A full weekly window with a later reset stops the account's primary choice.
        _write_quota([_quota_account("claude", [_full_window(3600)])])
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        custom_by_id = {
            tier["id"]: tier
            for group in cast(
                list[dict[str, Any]], _payload(listed["orchestration"])["custom_seats"]
            )
            for tier in cast(dict[str, dict[str, Any]], group["seats"]).values()
        }
        seat = _payload(custom_by_id["claude-w"])
        assert seat["fallback_position"] == 1 and seat["candidates"] == 2 and seat["usable"] == 1
        assert "fallbacks" not in seat
        assert "blocked_by" not in json.dumps(listed) and "choices" not in seat
        detail = _payload(
            _payload(
                (await client.call_tool("list_members", {"seat": "claude-w"})).structured_content
            )["seat"]
        )
        c0, c1 = cast(list[dict[str, object]], detail["candidates"])
        assert (
            c0["provider"] == "claude" and c0["available"] is False and c0["blocked_by"] == "quota"
        )
        assert "resets_at" in c0
        assert c1["provider"] == "grok" and c1["available"] is True

        picked = _payload((await _recommend(client)).structured_content)
        assert picked["seat"] == "claude-w"
        # Asking the decision model is announced first, under the id its result ends.
        running, line = _seat_picks()
        assert running["outcome"] == "running" and running["id"] == line["id"]
        assert running["picked"] is None and running["decider"] == line["decider"]
        assert [seat["probability"] for seat in running["seats"]] == [None, None]
        assert [c["status"] for c in running["seats"][0]["candidates"]] == ["skipped", "backup"]
        assert {k: line[k] for k in ("version", "mode", "access", "outcome", "picked")} == {
            "version": 1,
            "mode": "agn",
            "access": "write",
            "outcome": "picked",
            "picked": "claude-w",
        }
        assert line["task"] == "给设置页加一个开关" and line["error"] is None
        assert line["decider"] == {"source": "gemini", "model": decision_engine.GEMINI_MODEL}
        seats = {seat["id"]: seat for seat in line["seats"]}
        assert seats["claude-w"]["probability"] == 0.8 and seats["claude-w"]["kind"] == "custom"
        skipped, first = seats["claude-w"]["candidates"]
        assert skipped["status"] == "skipped" and skipped["by"] == "quota"
        assert skipped["provider"] == "claude" and skipped["model"] == "model-claude-w"
        assert skipped["reason"].startswith("quota exhausted (weekly) until ")
        assert isinstance(skipped["resets_at"], int) and skipped["resets_at"] > time.time() * 1000
        assert first == {
            "provider": "grok",
            "instance": None,
            "model": "backup",
            "effort": "low",
            "account": None,
            "status": "first",
            "reason": None,
            "resets_at": None,
            "by": None,
        }
        assert [c["status"] for c in seats["pi-w"]["candidates"]] == ["backup"]

        async def primary_usable() -> bool:
            detail = _payload(
                _payload(
                    (
                        await client.call_tool("list_members", {"seat": "claude-w"})
                    ).structured_content
                )["seat"]
            )
            primary = cast(list[dict[str, object]], detail["candidates"])[0]
            return primary["available"] is True and primary["provider"] == "claude"

        # Neither a past reset, a missing one, another model's window nor another account stops it.
        for windows, account in (
            ([_full_window(-60)], None),
            ([_full_window(None)], None),
            ([_full_window(3600, model="Opus")], None),
            ([_full_window(3600)], "someone-else"),
        ):
            _write_quota([_quota_account("claude", windows, account=account)])
            assert await primary_usable(), (windows, account)
        # A model window stops the model it names.
        _write_quota([_quota_account("claude", [_full_window(3600, model="Claude W")])])
        _write_own_seats(
            [
                _own_seat("claude-w", "claude", "write", model="claude-w-latest"),
                _own_seat("pi-w", "pi", "write"),
            ]
        )
        assert not await primary_usable()

        # Clearing the cooldown lifts what the tray checked before it; a later check stops again.
        cleared = await client.call_tool("clear_provider_cooldown", {"provider": "claude"})
        assert not cleared.is_error, cleared.content
        assert await primary_usable()
        _write_quota(
            [
                _quota_account(
                    "claude",
                    [_full_window(3600, model="Claude W")],
                    checked_at=int(time.time() * 1000) + 1000,
                )
            ]
        )
        assert not await primary_usable()


@pytest.mark.asyncio
async def test_recommendation_errors_are_distinguishable_and_never_retried(
    decision: _FakeDecisionClient,
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    _write_own_seats([_own_seat("a", "claude", "write"), _own_seat("b", "grok", "write")])
    async with Client(mcp) as client:
        missing = await _recommend(client)
        assert missing.is_error and str(missing.content).count("no_key")
        for content in ("{broken", json.dumps({"version": 1, "keys": {"gemini": 12345}})):
            (root / "decision-keys.json").write_text(content)
            broken = await _recommend(client)
            assert broken.is_error and "config_error" in str(broken.content)
            assert "12345" not in str(broken.content)
        _write_decision_key("  ")
        assert "no_key" in str((await _recommend(client)).content)
        _write_decision_key()
        assert decision.calls == []
        for code in ("network", "rate_limited", "auth", "rejected", "bad_response"):
            decision.result = DecisionError(code, f"{code} detail")  # type: ignore[arg-type]
            failed = await _recommend(client)
            assert failed.is_error and f"{code}: {code} detail" in str(failed.content)
        # One call per request, no retry and no fallback to another seat.
        assert len(decision.calls) == 5
        decision.result = ChoiceAnswer("not-offered", {}, None)
        stray = await _recommend(client)
        assert stray.is_error and "bad_response" in str(stray.content)
        # A broken catalog is a configuration error, not "off".
        (root / "seats.json").write_text("{broken")
        assert "config_error" in str((await _recommend(client)).content)
        # Each failed pick is recorded with the decision call's own code and text.
        lines = _seat_picks()
        picks = [line for line in lines if line["outcome"] != "running"]
        assert {pick["outcome"] for pick in picks} == {"failed"}
        # Every failure that asked the model ends a running line; a broken catalog asks none.
        running = [line["id"] for line in lines if line["outcome"] == "running"]
        assert running == [pick["id"] for pick in picks[:-1]]
        network = next(pick for pick in picks if pick["error"]["code"] == "network")
        assert network["error"]["message"] == "network detail"
        assert network["decider"]["source"] == "gemini" and len(network["seats"]) == 2
        assert picks[-1]["error"]["code"] == "config_error" and picks[-1]["seats"] == []


@pytest.mark.asyncio
async def test_a_key_with_a_line_break_is_a_config_error_that_does_not_quote_it(
    tmp_path: Path, decision: _FakeDecisionClient
) -> None:
    _write_own_seats([_own_seat("a", "claude", "write"), _own_seat("b", "grok", "write")])
    _write_decision_key("AIza-private-part\nX-Evil: 1")
    async with Client(mcp) as client:
        tasks = [
            _batch_task("一", "write", tmp_path / "x"),
            _batch_task("二", "write", tmp_path / "y"),
        ]
        for name, arguments in (
            ("recommend_seat", {"task": "x", "access": "write"}),
            ("start_agent", {"tasks": tasks}),
        ):
            result = await client.call_tool(name, arguments)
            text = str(result.content)
            assert result.is_error and "config_error" in text and "decision-keys.json" in text
            assert "AIza" not in text and "Evil" not in text and "private-part" not in text
        assert decision.calls == [] and decision.batches == []


def _started_count(listed: object) -> int:
    return len(cast(list[object], _payload(listed)["invocations"]))


@pytest.mark.asyncio
async def test_start_agent_auto_asks_the_decision_model_and_starts_in_one_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    _write_own_seats(
        [
            _own_seat("write-a", "claude", "write", effort="high"),
            _own_seat("write-b", "claude", "write", difficulty="hard"),
            _own_seat("read-c", "claude", "read", difficulty="easy"),
        ]
    )
    _write_decision_key()
    decision.result = ChoiceAnswer(
        "custom:role write-b",
        {"custom:role write-b": 0.8, "custom:role write-a": 0.2},
        confidence=0.9,
    )
    async with Client(mcp) as client:
        tools = await client.list_tools(cache_mode="refresh")
        by_name = {tool.name: tool for tool in tools.tools}
        start = by_name["start_agent"]
        assert "task" not in start.input_schema["properties"]
        assert "external" in (start.description or "")
        assert _task_schema(start.input_schema)["properties"]["seat"]["type"] == "string"
        assert start.output_schema is None

        started = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            seat="auto",
            access="write",
            prompt="给设置页加一个开关",
        )
        assert started["provider"] == "claude" and started["model"] == "model-write-b"
        assert "defaults_applied" not in started
        assert started["recommendation"] == {
            "seat": "write-b",
            "role": "role write-b",
            "difficulty": "hard",
            "confidence": 0.9,
            "decision_model_called": True,
        }
        # Only the prompt, the access and the candidate descriptions leave the machine.
        [(text, sent)] = decision.calls
        assert text == "Task:\n给设置页加一个开关\nRequired access: write"
        assert set(sent) == {"custom:role write-a", "custom:role write-b", "custom:role read-c"}
        _, pick = _seat_picks()
        assert (pick["mode"], pick["outcome"], pick["picked"]) == ("agn", "picked", "write-b")
        assert pick["task"] == "给设置页加一个开关"
        assert {seat["id"]: seat["probability"] for seat in pick["seats"]} == {
            "write-a": 0.2,
            "write-b": 0.8,
            "read-c": None,
        }
        # The history holds the real seat, so a resume keeps it.
        resumed = await _start_and_wait(client, session_id="session-e2e")
        assert resumed["model"] == "model-write-b"
        assert "defaults_applied" not in resumed
        # Explicit options win over the seat's, as with a named seat.
        explicit = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            seat="auto",
            access="write",
            prompt="again",
            provider_options={"model": "explicit"},
        )
        assert explicit["model"] == "explicit" and "defaults_applied" not in explicit
        assert _payload(explicit["recommendation"])["seat"] == "write-b"
        # A read request uses the same role pool.
        decision.result = ChoiceAnswer("custom:role read-c")
        decision.calls.clear()
        single = await _start_and_wait(
            client, cwd=str(tmp_path), seat="auto", access="read", prompt="look around"
        )
        recommendation = _payload(single["recommendation"])
        assert recommendation["seat"] == "read-c" and recommendation["difficulty"] == "easy"
        assert recommendation["decision_model_called"] is True and len(decision.calls) == 1
        decision.calls.clear()
        decision.result = ChoiceAnswer("custom:role write-b")
        # Read-only in an isolated directory may turn into implementation in the same thread:
        # the task stays read-only regardless of the selected role.
        staged = await _start_and_wait(
            client,
            cwd=str(_light_repo(tmp_path / "repo")),
            seat="auto",
            access="read",
            isolation={},
            # ASCII: the fake CLI reads stdin in the Windows locale encoding.
            prompt="find why the switch has no effect",
        )
        [(text, sent)] = decision.calls
        assert text == (
            "Task:\nfind why the switch has no effect\nRequired access: read\n"
            + seat_recommendation._STAGED_TASK  # pyright: ignore[reportPrivateUsage]
        )
        assert set(sent) == {"custom:role write-a", "custom:role write-b", "custom:role read-c"}
        recommendation = _payload(staged["recommendation"])
        assert recommendation["seat"] == "write-b"
        assert recommendation["note"] == seat_recommendation.STAGED_NOTE
        assert staged["access"] == "read" and "isolation" in staged
        assert "defaults_applied" not in staged
        # Turning to implementation: the resumed thread keeps the write seat and its default.
        implementing = await _start_and_wait(client, session_id="session-e2e")
        assert implementing["access"] == "write"
        assert "defaults_applied" not in implementing


@pytest.mark.asyncio
async def test_concurrent_writers_of_one_boss_in_one_checkout_isolate_all_but_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.mcp_tasks import AUTO_ISOLATION_APPLIED

    _install_fake_claude(tmp_path, monkeypatch)
    repo, other = (_light_repo(tmp_path / name) for name in ("repo", "other"))

    def write(prompt: str, cwd: Path) -> dict[str, object]:
        return {
            "tasks": [{"role": "check", "provider": "claude", "access": "write", "prompt": prompt}],
            "cwd": str(cwd),
        }

    async with Client(mcp) as client:
        # A writer running elsewhere makes the shared-checkout check await before registering.
        busy = _payload(
            (await client.call_tool("start_agent", write("sleep", other))).structured_content
        )
        try:
            results = await asyncio.gather(
                *(client.call_tool("start_agent", write("ok", repo)) for _ in range(2))
            )
            started = [_payload(result.structured_content) for result in results]
            await _finish(client, started)
            isolated = sorted("isolation" in item for item in started)
            assert isolated == [False, True], started
            assert (
                sum(
                    AUTO_ISOLATION_APPLIED in cast(list[str], item.get("defaults_applied", []))
                    for item in started
                )
                == 1
            )
        finally:
            await client.call_tool("cancel", {"id": busy["invocation_id"]})
            await _finish(client, [busy])


@pytest.mark.asyncio
async def test_start_agent_isolates_a_writer_where_another_of_the_boss_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    from agentnave.mcp_tasks import AUTO_ISOLATION_APPLIED

    _install_fake_claude(tmp_path, monkeypatch)
    _write_own_seats(
        [
            _own_seat("write-a", "claude", "write"),
            _own_seat("write-b", "claude", "write", difficulty="hard"),
            _own_seat("read-c", "claude", "read"),
            _own_seat("read-d", "claude", "read", difficulty="easy"),
        ]
    )
    _write_decision_key()
    pick = ChoiceAnswer("custom:role write-a", {"custom:role write-a": 1.0}, 1.0)
    read = ChoiceAnswer("custom:role read-c", {"custom:role read-c": 1.0}, 1.0)
    one, two = (_light_repo(tmp_path / name) for name in ("one", "two"))
    plain = tmp_path / "plain"
    plain.mkdir()

    async def run(
        answers: list[ChoiceAnswer], tasks: list[dict[str, object]]
    ) -> list[dict[str, Any]]:
        decision.answers = answers
        result = await client.call_tool("start_agent", {"tasks": tasks})
        assert not result.is_error, result.content
        found = cast(list[dict[str, Any]], _payload(result.structured_content)["results"])
        await _finish(client, found)
        return found

    def automatic(item: dict[str, Any]) -> bool:
        isolated = "isolation" in item
        assert isolated == (AUTO_ISOLATION_APPLIED in item.get("defaults_applied", [])), item
        return isolated

    async with Client(mcp) as client:
        # Two writers in one checkout: the first stays where it was sent, the next gets its own
        # directory; the reader does not.
        first, second, reader = await run(
            [pick, pick, read],
            [
                _batch_task("甲", "write", one),
                _batch_task("乙", "write", one),
                _batch_task("丙", "read", one),
            ],
        )
        assert not automatic(first) and automatic(second) and not automatic(reader)
        assert second["defaults_applied"] == [AUTO_ISOLATION_APPLIED]
        assert str(one) in second["isolation"]["path"]

        # Writers in different checkouts share nothing: none is isolated.
        assert not any(
            automatic(item)
            for item in await run(
                [pick, pick], [_batch_task("甲", "write", one), _batch_task("乙", "write", two)]
            )
        )

        # A writer of this boss still running there counts too, also for a single task and
        # from a subdirectory of the same checkout.
        busy = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "prompt": "sleep",
                                "seat": "write-a",
                                "access": "write",
                            }
                        ],
                        "cwd": str(one),
                    },
                )
            ).structured_content
        )
        assert "isolation" not in busy
        (one / "sub").mkdir()
        (one / "sub" / "file").write_text("x")
        subprocess.run(["git", "add", "sub"], cwd=one, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "-qm",
                "sub",
            ],
            cwd=one,
            check=True,
        )
        later = await _start_and_wait(
            client, cwd=str(one / "sub"), seat="write-b", access="write", prompt="later"
        )
        assert automatic(cast(dict[str, Any], later))
        await client.call_tool("cancel", {"id": busy["invocation_id"]})

        # The task's own isolation wins and is not automatic; it leaves the checkout free.
        own, after = await run(
            [pick, pick],
            [
                _batch_task("甲", "write", one, isolation={"ref": "main"}),
                _batch_task("乙", "write", one),
            ],
        )
        assert "isolation" in own and "defaults_applied" not in own
        assert not automatic(after)

        # A directory that cannot be isolated fails alone and is never started without one.
        before = _started_count((await client.call_tool("list")).structured_content)
        good, broken = await run(
            [pick, pick],
            [
                {"role": "check", "access": "write", "prompt": "甲", "cwd": str(plain)},
                {"role": "check", "access": "write", "prompt": "乙", "cwd": str(plain)},
            ],
        )
        assert good["status"] == "running" and "isolation" not in good
        assert broken["status"] == "not_started" and "invocation_id" not in broken
        assert broken["error"]["code"] == "start_failed"
        assert broken["error"]["message"].startswith("automatic isolation failed")
        assert "git" in broken["error"]["message"].lower()
        assert broken["recommendation"]["seat"] == "write-a"
        after_count = _started_count((await client.call_tool("list")).structured_content)
        assert after_count == before + 1

        # A read task with its own isolation Implementation may follow in its thread: its
        # seat remains eligible for follow-up work and the task stays read-only.
        staged, reader = await run(
            [pick, read],
            [_batch_task("查", "read", one, isolation={}), _batch_task("丙", "read", plain)],
        )
        (staged_text, staged_seats), (reader_text, reader_seats) = decision.batches[-1]
        assert (
            set(staged_seats)
            == set(reader_seats)
            == {f"custom:role {s}" for s in ("write-a", "write-b", "read-c", "read-d")}
        )
        assert "Implementation may follow" in staged_text
        assert "Implementation may follow" not in reader_text
        assert staged["recommendation"]["seat"] == "write-a"
        assert staged["recommendation"]["note"] == seat_recommendation.STAGED_NOTE
        assert staged["access"] == "read" and "isolation" in staged
        assert "defaults_applied" not in staged
        assert "note" not in reader["recommendation"] and "isolation" not in reader


def test_the_decision_model_reads_all_of_a_short_text_and_the_ends_of_a_long_one() -> None:
    from agentnave.seat_recommendation import MAX_DECISION_TEXT, clip_for_decision

    exact = "a" * 2000 + "b" * 2000
    assert MAX_DECISION_TEXT == 4000 and clip_for_decision(exact) == exact
    over = "h" * 3000 + "m" * 1 + "t" * 1000
    assert len(over) == 4001
    assert clip_for_decision(over) == "h" * 3000 + "\n…\n" + "t" * 1000
    long = "H" * 3000 + "M" * 50_000 + "T" * 1000
    clipped = clip_for_decision(long)
    assert clipped == "H" * 3000 + "\n…\n" + "T" * 1000 and "M" not in clipped
    # Characters, not bytes.
    assert clip_for_decision("字" * 4000) == "字" * 4000


@pytest.mark.asyncio
async def test_decision_model_receives_the_brief_and_forwarded_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    _write_own_seats(
        [_own_seat("write-a", "claude", "write"), _own_seat("write-b", "claude", "write")]
    )
    _write_decision_key()
    decision.result = ChoiceAnswer("custom:role write-a", {"custom:role write-a": 1.0}, 1.0)
    prompt = "START" + "x" * 3000 + "MIDDLE" + "y" * 1000 + "END"
    async with Client(mcp) as client:
        earlier = await _start_and_wait(client, cwd=str(tmp_path), seat="write-b")
        finished = _first(await client.call_tool("wait", {"ids": [earlier["invocation_id"]]}))
        forwarded = str(finished["message_id"])
        started = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            seat="auto",
            access="write",
            prompt=prompt,
            forward=[forwarded],
        )
        assert started["model"] == "model-write-a"
        [(text, sent)] = decision.calls
        assert text.startswith("Task:\nSTART") and text.endswith("\nRequired access: write")
        assert "Forwarded delivery summaries" in text
        assert "conclusion=OK" in text
        assert "MIDDLE" not in text and "fake claude" not in text + json.dumps(sent)
        # The decision request uses the head with no dispatch wrapper or source identifier.
        for added in ("noninteractive", forwarded, "read-only"):
            assert added not in text + json.dumps(sent)
        # A batch uses the same briefs as single-task dispatch.
        decision.calls.clear()
        decision.answers = [
            ChoiceAnswer("custom:role write-a", {"custom:role write-a": 1.0}, 1.0)
        ] * 2
        batch = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    _batch_task(prompt, "write", tmp_path, forward=[forwarded]),
                    _batch_task("short", "write", tmp_path),
                ]
            },
        )
        assert not batch.is_error, batch.content
        [sent_batch] = decision.batches
        assert [one for one, _ in sent_batch] == [
            text,
            "Task:\nshort\nRequired access: write",
        ]
        await _finish(
            client, cast(list[dict[str, object]], _payload(batch.structured_content)["results"])
        )
        # An explicit recommendation with no forward keeps the original prompt clipping.
        decision.calls.clear()
        long = _payload((await _recommend(client, task=prompt)).structured_content)
        assert long["seat"] == "write-a"
        assert (
            decision.calls[0][0]
            == f"Task:\n{prompt[:3000]}\n…\n{prompt[-1000:]}\nRequired access: write"
        )


@pytest.mark.asyncio
async def test_start_agent_auto_never_starts_when_the_decision_fails(
    tmp_path: Path, decision: _FakeDecisionClient
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    _write_own_seats(
        [
            _own_seat("claude-w", "claude", "write"),
            _own_seat("grok-w", "grok", "write"),
            _own_seat("codex-w", "codex", "write"),
        ]
    )
    arguments = {
        "prompt": "ok",
        "cwd": str(tmp_path),
        "seat": "auto",
        "access": "write",
    }
    async with Client(mcp) as client:

        async def refused(code: str) -> None:
            result = await client.call_tool("start_agent", dispatch_args(arguments))
            assert result.is_error and str(result.content).count(code), result.content
            assert _started_count((await client.call_tool("list")).structured_content) == 0

        await refused("no_key")
        (root / "decision-keys.json").write_text("{broken")
        await refused("config_error")
        _write_decision_key()
        for code in ("network", "rate_limited", "auth", "rejected", "bad_response"):
            decision.result = DecisionError(code, "detail")  # type: ignore[arg-type]
            await refused(f"{code}: detail")
        assert len(decision.calls) == 5  # no retry, no fallback to another seat
        # The decision picked the host's own CLI: its seat is named, nothing starts.
        decision.result = ChoiceAnswer("custom:role codex-w", {"custom:role codex-w": 0.9}, 0.9)
        native = _payload(
            (await client.call_tool("start_agent", dispatch_args(arguments))).structured_content
        )
        assert native["status"] == "not_started" and native["reason"] == "native_seat"
        assert native["seat"] == "codex-w" and native["provider"] == "codex"
        assert native["model"] == "model-codex-w"
        assert native["message"] == _native_seat_guidance(
            Host("codex", "env"), "model-codex-w", None
        )
        picked = _payload(native["recommendation"])
        assert picked["seat"] == "codex-w" and picked["native"] is True
        assert "nothing to wait for" in cast(str, native["next"])
        assert "invocation_id" not in native
        assert _started_count((await client.call_tool("list", {})).structured_content) == 0
        # Nothing can be dispatched.
        (root / "seats.json").write_text(
            json.dumps({"version": 1, "picker": "decision", "seats": []})
        )
        await refused("no_candidates")


@pytest.mark.asyncio
async def test_start_agent_auto_refuses_conflicting_arguments_before_any_decision(
    tmp_path: Path, decision: _FakeDecisionClient
) -> None:
    _write_own_seats([_own_seat("a", "claude", "write"), _own_seat("b", "grok", "write")])
    _write_decision_key()
    base = {"prompt": "ok", "cwd": str(tmp_path)}
    auto = {**base, "seat": "auto", "access": "write"}
    async with Client(mcp) as client:
        for arguments, expected in (
            ({**auto, "session_id": "native-1"}, "cannot be combined with session_id"),
            ({**auto, "provider": "claude"}, "cannot be combined with provider"),
            ({k: v for k, v in auto.items() if k != "access"}, "needs access"),
            ({k: v for k, v in auto.items() if k != "cwd"}, "cwd is required"),
            ({**auto, "task": "x"}, "tasks.0.task: extra inputs are not permitted"),
        ):
            result = await client.call_tool("start_agent", dispatch_args(arguments))
            assert result.is_error and expected in str(result.content), (arguments, result.content)
        assert decision.calls == []


@pytest.mark.asyncio
async def test_a_slow_decision_does_not_block_other_calls(decision: _FakeDecisionClient) -> None:
    _write_own_seats([_own_seat("a", "claude", "write"), _own_seat("b", "grok", "write")])
    _write_decision_key()
    decision.result = ChoiceAnswer(
        "custom:role a", {"custom:role a": 0.6, "custom:role b": 0.4}, 0.6
    )
    decision.delay = 1.0
    order: list[str] = []
    async with Client(mcp) as client:

        async def run(name: str, tool: str, arguments: dict[str, object]) -> None:
            await client.call_tool(tool, arguments)
            order.append(name)

        await asyncio.gather(
            run("recommend", "recommend_seat", {"task": "x", "access": "write"}),
            run("members", "list_members", {}),
            run("list", "list", {}),
        )
    # The blocking HTTP call runs in a worker thread: the others finish while it waits.
    assert order[-1] == "recommend" and set(order[:2]) == {"members", "list"}


@pytest.mark.asyncio
async def test_a_removed_decision_source_is_refused_and_never_falls_back_to_gemini(
    decision: _FakeDecisionClient,
) -> None:
    _write_own_seats(
        [_own_seat("a", "claude", "write")],
        decision_provider="ollama",
        decision_model="qwen3:0.6b",
        decision_base_url="http://127.0.0.1:11434",
    )
    _write_decision_key()  # a Gemini key is saved, and still nothing goes to Google
    async with Client(mcp) as client:
        result = await client.call_tool("recommend_seat", {"task": "x", "access": "write"})
        text = str(result.content)
        assert result.is_error and "config_error" in text and "removed" in text, text
        assert "Settings → Orchestration & seats → Decision model" in text
        # The seats themselves stay in the catalog.
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        custom_ids = {
            tier["id"]
            for group in cast(
                list[dict[str, Any]], _payload(listed["orchestration"])["custom_seats"]
            )
            for tier in cast(dict[str, dict[str, Any]], group["seats"]).values()
        }
        assert "a" in custom_ids
    assert decision.calls == [] and decision.batches == []


@pytest.mark.asyncio
async def test_a_broken_decision_target_blocks_automatic_selection_only(
    tmp_path: Path, decision: _FakeDecisionClient
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    _write_own_seats([_own_seat("a", "claude", "write")])
    _write_decision_key()
    (root / "decision-model.json").write_text("{broken")
    tasks = [_batch_task("一", "write", tmp_path / "x"), _batch_task("二", "write", tmp_path / "y")]
    async with Client(mcp) as client:
        # The picker is on, so the decision tools and seat='auto' stay published.
        tools = {tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools}
        assert {"recommend_seat", "start_agent"} <= set(tools)
        assert 'seat="auto"' in (tools["start_agent"].description or "")
        assert "seat" in _task_schema(tools["start_agent"].input_schema)["properties"]
        recommend_args = {"task": "x", "access": "write"}
        calls = (
            ("recommend_seat", recommend_args),
            ("start_agent", {"tasks": tasks}),
            (
                "start_agent",
                {
                    "tasks": [{"role": "check", "prompt": "ok", "seat": "auto", "access": "write"}],
                    "cwd": str(tmp_path),
                },
            ),
        )
        for name, arguments in calls:
            result = await client.call_tool(name, arguments)
            assert result.is_error and "config_error" in str(result.content), (name, result.content)
            assert "not_enabled" not in str(result.content)
            assert "decision-model.json" in str(result.content)
        assert decision.calls == [] and decision.batches == []
        assert _started_count((await client.call_tool("list")).structured_content) == 0
        # Switching back to manual selection leaves the broken target unused.
        _write_own_seats([_own_seat("a", "claude", "write")], picker="boss")
        tools = {tool.name for tool in (await client.list_tools(cache_mode="refresh")).tools}
        assert tools == set(EXPECTED_TOOLS)
        refused = await client.call_tool("start_agent", {"tasks": tasks})
        assert refused.is_error and "pass provider, or seat" in str(refused.content)
        refused = await client.call_tool("recommend_seat", recommend_args)
        assert refused.is_error and "not_enabled" in str(refused.content)


def _light_repo(path: Path) -> Path:
    """A Git repository with one empty commit, enough for an isolated directory."""
    path.mkdir(exist_ok=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], cwd=path, check=True)
    return path


def _batch_task(task: str, access: str, cwd: Path, **extra: object) -> dict[str, object]:
    # Several writers are isolated, which needs a repository; one that is not fails alone.
    if access == "write" and not (cwd / ".git").exists():
        _light_repo(cwd)
    cwd.mkdir(exist_ok=True)
    return {"role": "check", "access": access, "prompt": task, "cwd": str(cwd), **extra}


async def _finish(client: Client, results: Sequence[Mapping[str, object]]) -> None:
    ids = [str(item["invocation_id"]) for item in results if "invocation_id" in item]
    if ids:
        waited: dict[str, object] = {}
        for _ in range(20):
            waited = _payload((await client.call_tool("wait", {"ids": ids})).structured_content)
            if waited["all_finished"]:
                return
            ids = cast(list[str], waited["pending_ids"])
        raise AssertionError(f"the started tasks did not finish: {waited}")


@pytest.mark.asyncio
async def test_start_agent_chooses_every_seat_in_one_decision_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    _write_own_seats(
        [
            _own_seat("write-a", "claude", "write"),
            _own_seat("write-b", "claude", "write", difficulty="hard"),
            _own_seat("read-c", "claude", "read"),
            _own_seat("read-d", "claude", "read", difficulty="easy"),
        ]
    )
    _write_decision_key()
    decision.answers = [
        ChoiceAnswer(
            "custom:role write-a", {"custom:role write-a": 0.8, "custom:role write-b": 0.2}, 0.8
        ),
        ChoiceAnswer(
            "custom:role read-d", {"custom:role read-c": 0.4, "custom:role read-d": 0.6}, 0.6
        ),
        ChoiceAnswer(
            "custom:role write-b", {"custom:role write-a": 0.3, "custom:role write-b": 0.7}, 0.7
        ),
    ]
    async with Client(mcp) as client:
        tools = await client.list_tools(cache_mode="refresh")
        published = {tool.name: tool for tool in tools.tools}
        schema = published["start_agent"].input_schema
        assert set(schema["properties"]) == {
            "tasks",
            "cwd",
            "title",
            "manager_model",
            "manager_session_id",
            "wait",
        }
        assert schema["properties"]["tasks"]["minItems"] == 1
        assert published["start_agent"].output_schema is None
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    _batch_task("加开关", "write", tmp_path / "one", role="开关"),
                    _batch_task("看日志", "read", tmp_path / "two"),
                    _batch_task("写文档", "write", tmp_path / "three"),
                ]
            },
        )
        assert not result.is_error, result.content
        payload = _payload(result.structured_content)
        # One decision request for all three, each with its own access's candidates.
        assert decision.calls == [] and len(decision.batches) == 1
        assert [(text, set(candidates)) for text, candidates in decision.batches[0]] == [
            (
                "Task:\n加开关\nRequired access: write",
                {f"custom:role {s}" for s in ("write-a", "write-b", "read-c", "read-d")},
            ),
            (
                "Task:\n看日志\nRequired access: read",
                {f"custom:role {s}" for s in ("write-a", "write-b", "read-c", "read-d")},
            ),
            (
                "Task:\n写文档\nRequired access: write",
                {f"custom:role {s}" for s in ("write-a", "write-b", "read-c", "read-d")},
            ),
        ]
        results = cast(list[dict[str, object]], payload["results"])
        assert [(item["provider"], item["model"]) for item in results] == [
            ("claude", "model-write-a"),
            ("claude", "model-read-d"),
            ("claude", "model-write-b"),
        ]
        picked = [_payload(item["recommendation"]) for item in results]
        assert [one["seat"] for one in picked] == ["write-a", "read-d", "write-b"]
        assert [one["difficulty"] for one in picked] == ["medium", "easy", "hard"]
        assert all("candidates" not in one for one in picked)
        assert all(one["decision_model_called"] is True for one in picked)
        assert [item["access"] for item in results] == ["write", "read", "write"]
        assert payload["next"] == wait_guidance.CODEX_WAIT_NEXT
        await _finish(client, results)


@pytest.mark.asyncio
async def test_one_task_that_cannot_start_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    _write_own_seats(
        [
            _own_seat("write-a", "claude", "write"),
            _own_seat("write-b", "claude", "write", difficulty="hard"),
            _own_seat("codex-w", "codex", "write", difficulty="easy"),
            _own_seat("read-solo", "claude", "read"),
        ]
    )
    _write_decision_key()
    decision.answers = [
        DecisionError("bad_response", "The decision model chose no listed seat."),
        ChoiceAnswer("custom:role read-solo"),
        ChoiceAnswer("custom:role codex-w", {"custom:role codex-w": 0.9}, 0.9),
        ChoiceAnswer(
            "custom:role write-b", {"custom:role write-b": 0.8, "custom:role write-a": 0.2}, 0.8
        ),
    ]
    async with Client(mcp) as client:
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    _batch_task("一", "write", tmp_path / "one"),
                    _batch_task("二", "read", tmp_path / "two"),
                    _batch_task("三", "write", tmp_path / "three"),
                    _batch_task("四", "write", tmp_path / "four"),
                ]
            },
        )
        assert not result.is_error, result.content
        results = cast(list[dict[str, object]], _payload(result.structured_content)["results"])
        assert len(decision.batches) == 1 and len(decision.batches[0]) == 4
        bad, solo, native, started = results
        assert bad["status"] == "not_started"
        assert _payload(bad["error"])["code"] == "bad_response" and "recommendation" not in bad
        assert solo["model"] == "model-read-solo"
        assert _payload(solo["recommendation"])["decision_model_called"] is True
        assert native["status"] == "not_started"
        assert native["reason"] == "native_seat"
        assert _payload(native["error"])["code"] == "native_seat"
        assert _payload(native["recommendation"])["native"] is True
        # The same receipt start_agent gives: the host's subagent needs the seat and its settings.
        assert native["seat"] == "codex-w" and native["provider"] == "codex"
        assert native["model"] == "model-codex-w"
        assert native["message"] == _native_seat_guidance(
            Host("codex", "env"), "model-codex-w", None
        )
        assert "invocation_id" not in native and "conversation_id" not in native
        assert started["model"] == "model-write-b"
        # Only the two that started are waited for; the unstarted ones left nothing behind.
        listed = _payload((await client.call_tool("list")).structured_content)
        assert len(cast(list[object], listed["invocations"])) == 2
        await _finish(client, results)


@pytest.mark.asyncio
async def test_a_task_without_candidates_is_left_out_of_the_decision_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    images = [
        _own_seat(name, "claude", "write", kind="image")
        for name in ("image-generator", "image-other")
    ]
    for image in images:
        del image["difficulty"]
    _write_own_seats(images)
    _write_decision_key()
    decision.answers = [ChoiceAnswer("image:image-generator")] * 2
    async with Client(mcp) as client:
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    _batch_task("读", "read", tmp_path / "one"),
                    _batch_task("写", "write", tmp_path / "two"),
                    _batch_task("再写", "write", tmp_path / "three"),
                ]
            },
        )
        assert not result.is_error, result.content
        results = cast(list[dict[str, object]], _payload(result.structured_content)["results"])
        assert _payload(results[0]["error"])["code"] == "no_candidates"
        assert [item["status"] for item in results[1:]] == ["running", "running"]
        assert len(decision.batches[0]) == 2
        await _finish(client, results)
        # Nothing to decide at all: no key is needed, and nothing starts.
        (Path(os.environ["AGENTNAVE_DATA_DIR"]) / "decision-keys.json").unlink()
        decision.batches.clear()
        none = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    _batch_task("读", "read", tmp_path / "a"),
                    _batch_task("读", "read", tmp_path / "b"),
                ]
            },
        )
        assert not none.is_error
        nothing = _payload(none.structured_content)
        codes = [
            _payload(item["error"])["code"]
            for item in cast(list[dict[str, object]], nothing["results"])
        ]
        assert codes == ["no_candidates", "no_candidates"]
        assert "next" not in nothing and decision.batches == []


@pytest.mark.asyncio
async def test_start_agent_never_starts_when_the_decision_fails_as_a_whole(
    tmp_path: Path, decision: _FakeDecisionClient
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    _write_own_seats([_own_seat("a", "claude", "write"), _own_seat("b", "grok", "write")])
    tasks = [_batch_task("一", "write", tmp_path / "x"), _batch_task("二", "write", tmp_path / "y")]
    async with Client(mcp) as client:

        async def refused(code: str) -> None:
            result = await client.call_tool("start_agent", {"tasks": tasks})
            assert result.is_error and str(result.content).count(code), result.content
            assert _started_count((await client.call_tool("list")).structured_content) == 0

        await refused("no_key")
        (root / "decision-keys.json").write_text("{broken")
        await refused("config_error")
        _write_decision_key()
        for code in ("network", "rate_limited", "auth", "rejected", "bad_response"):
            decision.answers = DecisionError(code, "detail")  # type: ignore[arg-type]
            await refused(f"{code}: detail")
        assert len(decision.batches) == 5  # one request each: no retry, no other seat
        assert decision.calls == []


@pytest.mark.asyncio
async def test_start_agent_checks_everything_free_before_any_decision(
    tmp_path: Path, decision: _FakeDecisionClient
) -> None:
    _write_own_seats([_own_seat("a", "claude", "write"), _own_seat("b", "grok", "write")])
    _write_decision_key()
    (Path(os.environ["AGENTNAVE_DATA_DIR"]) / "settings.json").write_text(
        json.dumps({"version": 1, "max_running": 2})
    )
    good = _batch_task("一", "write", tmp_path / "x")
    async with Client(mcp) as client:

        async def refused(arguments: dict[str, object], expected: str) -> None:
            result = await client.call_tool("start_agent", arguments)
            assert result.is_error and expected in str(result.content), result.content
            assert decision.batches == [] and decision.calls == []

        # More tasks than the App's limit allows.
        await refused({"tasks": [good, good, good]}, "too_many_tasks")
        # A task with no directory, a missing one, a bad role.
        await refused({"tasks": [good, {**good, "cwd": None}]}, "tasks[1]: cwd is required")
        await refused(
            {"tasks": [good, {**good, "cwd": str(tmp_path / "gone")}]},
            "tasks[1]: cwd is not a directory",
        )
        await refused(
            {"tasks": [good, {k: v for k, v in good.items() if k != "role"}]},
            "tasks[1]: role is required",
        )
        await refused({"tasks": [good, {**good, "role": "x" * 41}]}, "tasks[1]: role must contain")
        # What the tool does not take.
        await refused(
            {"tasks": [good, good], "seat": "a"}, "Unknown argument(s) for start_agent: seat"
        )
        for key in ("provider", "conversation_id", "wait", "provider_options"):
            await refused({"tasks": [good, {**good, key: "x"}]}, key)
        await refused(
            {"tasks": [good, {"prompt": "resume", "session_id": "s-1", "isolation": {}}]},
            "isolation cannot be combined with session_id",
        )
        await refused(
            {"tasks": [good, {"prompt": "resume", "session_id": "s-1", "seat": "auto"}]},
            "seat='auto' cannot be combined with session_id",
        )
        await refused(
            {
                "tasks": [
                    {"prompt": "r1", "session_id": "dup-sess"},
                    {"prompt": "r2", "session_id": "dup-sess"},
                ]
            },
            "duplicate session_id 'dup-sess'",
        )
        await refused(
            {
                "tasks": [
                    good,
                    {"prompt": "resume", "session_id": "s-1", "cwd": "relative/path"},
                ]
            },
            "tasks[1]: cwd must be an absolute path",
        )
        await refused(
            {"tasks": [good, {k: v for k, v in good.items() if k != "access"}]},
            "tasks[1]: seat='auto' needs access",
        )
        await refused({"tasks": [good, {**good, "task": "summary"}]}, "task")
        await refused({"tasks": []}, "tasks")
        await refused({"tasks": [good] * 9}, "tasks")
        # The directory a top-level cwd gives is checked the same way.
        await refused(
            {"tasks": [{k: v for k, v in good.items() if k != "cwd"}] * 2, "cwd": "relative"},
            "tasks[0]: cwd must be an absolute path",
        )


@pytest.mark.asyncio
async def test_start_agent_refuses_the_whole_call_beyond_the_free_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    _write_own_seats([_own_seat("a", "claude", "write"), _own_seat("b", "claude", "write")])
    _write_decision_key()
    (Path(os.environ["AGENTNAVE_DATA_DIR"]) / "settings.json").write_text(
        json.dumps({"version": 1, "max_running": 3})
    )
    async with Client(mcp) as client:
        busy = await client.call_tool(
            "start_agent",
            {"tasks": [{"role": "check", "prompt": "sleep", "seat": "a"}], "cwd": str(tmp_path)},
        )
        assert not busy.is_error, busy.content
        result = await client.call_tool(
            "start_agent",
            {"tasks": [_batch_task("x", "write", tmp_path / str(i)) for i in range(3)]},
        )
        assert result.is_error and "capacity" in str(result.content)
        assert "Nothing was started" in str(result.content)
        assert decision.batches == []
        assert _started_count((await client.call_tool("list")).structured_content) == 1
        await client.call_tool(
            "cancel", {"ids": [_payload(busy.structured_content)["invocation_id"]]}
        )


def _write_account_limits(**limits: int | None) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    (root / "settings.json").write_text(json.dumps({"version": 1, "account_concurrency": limits}))


def _two_claude_accounts(tmp_path: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    listed = [
        {
            "id": name,
            "provider": "claude",
            "label": name,
            "dir": str(tmp_path / name),
            "managed": False,
        }
        for name in ("work", "spare")
    ]
    (root / "accounts.json").write_text(json.dumps({"version": 1, "accounts": listed}))


@pytest.mark.asyncio
@pytest.mark.parametrize("random_candidates", [False, True])
async def test_full_accounts_send_new_threads_to_the_next_seat_choice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decision: _FakeDecisionClient,
    random_candidates: bool,
) -> None:
    from agentnave import seat_fallbacks

    _install_fake_claude(tmp_path, monkeypatch)
    _two_claude_accounts(tmp_path)
    _write_decision_key()
    _write_account_limits(claude=1)
    seat = _own_seat(
        "a",
        "claude",
        "read",
        account="work",
        fallbacks=[{"provider": "claude", "model": "spare-model", "account": "spare"}],
    )
    _write_own_seats([seat], random_candidates=random_candidates)

    def first_candidate(_count: int) -> int:
        return 0

    monkeypatch.setattr(seat_fallbacks, "draw_below", first_candidate)
    task = {"prompt": "sleep", "cwd": str(tmp_path), "seat": "a", "manager_session_id": "boss-1"}

    async def listed(client: Client) -> dict[str, object]:
        members = _payload((await client.call_tool("list_members", {})).structured_content)
        custom_by_id = {
            tier["id"]: tier
            for group in cast(
                list[dict[str, Any]], _payload(members["orchestration"])["custom_seats"]
            )
            for tier in cast(dict[str, dict[str, Any]], group["seats"]).values()
        }
        return _payload(custom_by_id["a"])

    async with Client(mcp) as client:
        first = _payload(
            (await client.call_tool("start_agent", dispatch_args(task))).structured_content
        )
        assert first["account"] == "work"
        status = await listed(client)
        assert status["candidates"] == 2 and status["usable"] == 1
        if not random_candidates:
            assert status["fallback_position"] == 1
        else:
            assert "fallback_position" not in status
        detail = _payload(
            _payload((await client.call_tool("list_members", {"seat": "a"})).structured_content)[
                "seat"
            ]
        )
        c0, c1 = cast(list[dict[str, object]], detail["candidates"])
        assert c0["account"] == "work" and c0["available"] is False and c0["blocked_by"] == "limit"
        assert c1["account"] == "spare" and c1["available"] is True
        # One seat is left, so the decision model is not called and auto takes the fallback.
        auto = await client.call_tool(
            "start_agent", dispatch_args({**task, "seat": "auto", "access": "read"})
        )
        assert not auto.is_error, auto.content
        second = _payload(auto.structured_content)
        assert second["account"] == "spare"
        if not random_candidates:
            receipt = _payload(second["seat_fallback"])
            assert "account 'work' is at its per-account concurrency limit of 1" in str(receipt)

        status = await listed(client)
        assert status["available"] is False and "limit of 1" in str(status["reason"])
        none_left = await client.call_tool("start_agent", dispatch_args(task))
        assert none_left.is_error and "No other choice of this seat" in str(none_left.content)
        # A named CLI or account is never switched.
        named = await client.call_tool(
            "start_agent", dispatch_args({**task, "provider": "claude", "account": "work"})
        )
        assert named.is_error and "claude account 'work' allows 1" in str(named.content)
        assert "No other choice" not in str(named.content)
        for item in (first, second):
            await client.call_tool("cancel", {"id": item["invocation_id"]})


@pytest.mark.asyncio
async def test_a_seat_falls_back_to_a_clean_account_that_has_its_own_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _ = decision
    _install_fake_claude(tmp_path, monkeypatch)
    _two_claude_accounts(tmp_path)
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    document = json.loads((root / "accounts.json").read_text())
    document["accounts"] += [
        {
            "id": f"clean-{name}",
            "provider": "claude",
            "label": f"clean-{name}",
            "dir": str(tmp_path / f"clean-{name}"),
            "managed": True,
            "kind": "clean",
            "shares": name,
        }
        for name in ("work", "spare")
    ]
    (root / "accounts.json").write_text(json.dumps(document))
    _write_decision_key()
    _write_account_limits(claude=1)
    fallbacks = [
        {"provider": "claude", "model": "spare-model", "account": "clean-work"},
        {"provider": "claude", "model": "spare-model", "account": "clean-spare"},
    ]
    _write_own_seats([_own_seat("a", "claude", "read", account="work", fallbacks=fallbacks)])
    task = {"prompt": "sleep", "cwd": str(tmp_path), "seat": "a", "manager_session_id": "boss-1"}
    async with Client(mcp) as client:
        first = _payload(
            (await client.call_tool("start_agent", dispatch_args(task))).structured_content
        )
        assert first["account"] == "work"
        # clean-work spends work's only slot, so the seat moves on to the clean account of spare.
        second = await client.call_tool("start_agent", dispatch_args(task))
        assert not second.is_error, second.content
        assert _payload(second.structured_content)["account"] == "clean-spare"
        for item in (first, _payload(second.structured_content)):
            await client.call_tool("cancel", {"id": item["invocation_id"]})


@pytest.mark.asyncio
async def test_a_slot_taken_between_choosing_and_starting_chooses_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    from agentnave import account_limits

    _ = decision
    _install_fake_claude(tmp_path, monkeypatch)
    _two_claude_accounts(tmp_path)
    _write_account_limits(claude=1)
    fallback = {"provider": "claude", "model": "spare-model", "account": "spare"}
    _write_own_seats([_own_seat("a", "claude", "write", account="work", fallbacks=[fallback])])
    snapshot = account_limits.full_accounts
    stolen: list[account_limits.AccountSlotClaim] = []

    def raced(candidates: object) -> dict[tuple[str, str | None], int]:
        found = snapshot(cast(list[tuple[str, str | None]], list(cast(list[object], candidates))))
        if not stolen:  # another server takes the slot right after this one looked
            stolen.append(account_limits.acquire_slot("claude", "work"))
        return found

    monkeypatch.setattr(account_limits, "full_accounts", raced)
    async with Client(mcp) as client:
        started = await _start_and_wait(client, cwd=str(tmp_path), seat="a")
        assert started["account"] == "spare"
        assert "limit of 1" in str(started["seat_fallback"])
    stolen[0].release()


@pytest.mark.asyncio
async def test_start_agent_spreads_a_batch_over_accounts_as_they_fill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    _two_claude_accounts(tmp_path)
    _write_decision_key()
    _write_account_limits(claude=1)
    fallback = {"provider": "claude", "model": "spare-model", "account": "spare"}
    _write_own_seats(
        [
            _own_seat("a", "claude", "read", account="work", fallbacks=[fallback]),
            _own_seat("b", "claude", "read", difficulty="hard"),
        ]
    )
    decision.answers = [ChoiceAnswer("custom:role a", {"custom:role a": 0.9}, confidence=0.9)] * 3
    one = {"role": "check", "access": "read", "prompt": "sleep"}
    async with Client(mcp) as client:
        result = await client.call_tool(
            "start_agent",
            {"cwd": str(tmp_path), "manager_session_id": "boss-1", "tasks": [one, one, one]},
        )
        assert not result.is_error, result.content
        results = [
            _payload(item)
            for item in cast(list[object], _payload(result.structured_content)["results"])
        ]
        assert [item.get("account") for item in results] == ["work", "spare", None]
        assert results[2]["status"] == "not_started"
        assert "per-account concurrency limit" in str(results[2]["error"])
        for item in results[:2]:
            await client.call_tool("cancel", {"id": item["invocation_id"]})


@pytest.mark.asyncio
async def test_start_agent_takes_batches_in_every_mode_with_per_item_seats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    _write_own_seats([_own_seat("a", "claude", "write")], picker="boss")
    claude = {"role": "check", "provider": "claude", "prompt": "ok"}
    async with Client(mcp) as client:
        tools = await client.list_tools(cache_mode="refresh")
        assert [tool.name for tool in tools.tools] == EXPECTED_TOOLS
        result = await client.call_tool(
            "start_agent",
            {"tasks": [claude, {**claude, "access": "read"}], "cwd": str(tmp_path)},
        )
        assert not result.is_error, result.content
        found = cast(list[dict[str, Any]], _payload(result.structured_content)["results"])
        assert [item["provider"] for item in found] == ["claude", "claude"]
        assert decision.batches == [] and decision.calls == []
        await _finish(client, found)

        # ChoiceAnswer mode: only the items without a seat or provider go to the decision model,
        # in one request; a named seat and a named CLI start as they would alone.
        _write_own_seats(
            [
                _own_seat("a", "claude", "read"),
                _own_seat("c", "claude", "read", difficulty="hard"),
                _own_seat("b", "claude", "write"),
            ]
        )
        _write_decision_key()
        decision.answers = [ChoiceAnswer("custom:role a", {"custom:role a": 1.0}, 1.0)]
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "prompt": "ok", "seat": "b", "access": "read"},
                    {"role": "check", "prompt": "ok", "access": "read"},
                    {**claude, "access": "read"},
                ],
                "cwd": str(tmp_path),
            },
        )
        assert not result.is_error, result.content
        assert decision.batch_keys == ["role2"]
        named, auto, cli = cast(
            list[dict[str, Any]], _payload(result.structured_content)["results"]
        )
        assert auto["recommendation"]["seat"] == "a" and auto["model"] == "model-a"
        assert named["model"] == "model-b" and "recommendation" not in named
        assert "recommendation" not in cli and cli["provider"] == "claude"
        [questions] = decision.batches or [[call] for call in decision.calls]
        assert len(questions) == 1
        await _finish(client, [auto, named, cli])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wait", "started", "expected"),
    [(False, 2, 0), (False, 1, 0), (True, 1, 0), (True, 2, 1), (False, 0, 1), (True, 0, 1)],
)
async def test_batch_refreshes_the_inbox_once_whatever_follows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wait: bool, started: int, expected: int
) -> None:
    from agentnave import mcp_dispatch

    refreshed: list[str] = []
    left = iter(range(2))

    async def start(*_args: object) -> dict[str, object]:
        index = next(left)
        return (
            {"status": "running", "invocation_id": f"i{index}"}
            if index < started
            else {"status": "not_started", "error": {"code": "start_failed", "message": "no"}}
        )

    async def gather(*_args: object, **_kwargs: object) -> None:
        assert refreshed == ["refresh"]  # before the results are gathered

    def point(*_args: object) -> None:
        refreshed.append("point")  # the real one refreshes itself

    def refresh(_runtime: object) -> None:
        refreshed.append("refresh")

    async with Client(mcp) as client:
        monkeypatch.setattr(mcp_dispatch, "_started", start)
        monkeypatch.setattr(mcp_dispatch, "wait_for_handles", gather)
        monkeypatch.setattr(mcp_dispatch, "point_at_wait", point)
        monkeypatch.setattr(mcp_runtime.Runtime, "refresh_inbox", refresh)
        task = {"role": "check", "provider": "claude", "prompt": "ok"}
        result = await client.call_tool(
            "start_agent", {"tasks": [task, task], "cwd": str(tmp_path), "wait": wait}
        )
        assert not result.is_error, result.content
        assert refreshed == (["refresh"] if expected else ["point"])
        monkeypatch.undo()


@pytest.mark.asyncio
async def test_start_agent_wait_gathers_every_task_or_returns_when_one_needs_the_boss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    plain = tmp_path / "plain"
    plain.mkdir()

    def tasks(*prompts: str, **extra: object) -> list[dict[str, object]]:
        return [
            {"role": "check", "provider": "claude", "prompt": prompt, **extra} for prompt in prompts
        ]

    async with Client(mcp) as client:
        # Every task ends before the call returns, all in one reply within the cap.
        answer = await client.call_tool(
            "start_agent",
            {"tasks": tasks("ok", "finish", "ok"), "cwd": str(tmp_path), "wait": True},
        )
        assert len(cast(TextContent, answer.content[0]).text.encode("utf-8")) <= 8000
        receipt = _payload(answer.structured_content)
        waited = _payload(receipt["wait"])
        updates = cast(list[dict[str, Any]], waited["updates"])
        started = [item["invocation_id"] for item in cast(list[dict[str, Any]], receipt["results"])]
        # An unexpected failed end wakes the gathering early. Collect the rest for diagnosis.
        if waited["all_finished"] is True:
            assert waited["pending_ids"] == []
            assert "next" not in receipt and "next" not in waited
        else:
            assert any(update["status"] in ("failed", "blocked") for update in updates)
            pending: list[str] = list(cast(list[str], waited["pending_ids"]))
            while pending:
                more = _payload(
                    (await client.call_tool("wait", {"ids": pending})).structured_content
                )
                arrived = cast(list[dict[str, Any]], more["updates"])
                updates += arrived
                received = {str(update["invocation_id"]) for update in arrived}
                pending = [handle for handle in pending if handle not in received]
        assert sorted(update["invocation_id"] for update in updates) == sorted(started)
        assert all(update["status"] != "running" for update in updates)
        assert all(update["status"] == "succeeded" for update in updates), updates

        # Not every task started: the call answers at once with what started and what not.
        receipt = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": tasks("sleep", "sleep", access="write"),
                        "cwd": str(plain),
                        "wait": True,
                    },
                )
            ).structured_content
        )
        good, broken = cast(list[dict[str, Any]], receipt["results"])
        assert good["status"] == "running" and broken["status"] == "not_started", receipt
        assert broken["error"]["message"].startswith("automatic isolation failed")
        assert "wait" not in receipt and "wait" in str(receipt["next"])
        await client.call_tool("cancel", {"id": good["invocation_id"]})
        # A blocked task needs the boss (last: its CLI is then cooling down): the call returns while the other still runs.
        began = time.monotonic()
        receipt = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {"tasks": tasks("sleep", "blocker"), "cwd": str(tmp_path), "wait": True},
                )
            ).structured_content
        )
        assert time.monotonic() - began < 20
        sleeping, blocked = (
            item["invocation_id"] for item in cast(list[dict[str, Any]], receipt["results"])
        )
        waited = _payload(receipt["wait"])
        assert waited["all_finished"] is False and sleeping in waited["pending_ids"]
        [update] = cast(list[dict[str, Any]], waited["updates"])
        assert update["invocation_id"] == blocked and update["reason"] == "execution_blocked"
        assert "wait" in str(receipt["next"])
        for handle in (sleeping, blocked):
            await client.call_tool("cancel", {"id": handle})


@pytest.mark.asyncio
async def test_review_seat_fallback_dispatch_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root = tmp_path / "data"
    provider_health.record(root, "claude", "auth", "first")
    (root / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {
                    "correctness-reviewer": {
                        "provider": "claude",
                        "model": "first",
                        "fallbacks": [{"provider": "claude", "model": "second", "effort": "low"}],
                    }
                },
            }
        )
    )
    async with Client(mcp) as client:
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        seat = _payload(_payload(listed["review"])["review-main"])
        assert seat["candidates"] == 2 and seat["usable"] == 1 and seat["fallback_position"] == 1
        assert "fallbacks" not in seat
        review_detail = _payload(
            _payload(
                (await client.call_tool("list_members", {"seat": "review-main"})).structured_content
            )["seat"]
        )
        r0, r1 = cast(list[dict[str, object]], review_detail["candidates"])
        assert r0["model"] == "first" and r0["available"] is False
        assert r1["model"] == "second" and r1["available"] is True
        started = await _start_and_wait(client, cwd=str(tmp_path), role="correctness-reviewer")
        assert started["model"] == "second"
        receipt = _payload(started["seat_fallback"])
        assert receipt["position"] == 1 and "auth" in str(receipt["skipped"])
        assert "user setting; do not redispatch" in str(receipt["note"])
        explicit = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "correctness-reviewer", "provider": "claude", "prompt": "ok"}],
                "cwd": str(tmp_path),
            },
        )
        assert explicit.is_error and "first" in str(explicit.content)
        resumed = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"session_id": "session-e2e", "role": "correctness-reviewer", "prompt": "ok"}
                ]
            },
        )
        assert resumed.is_error and "auth" in str(resumed.content)
        provider_health.record(root, "claude", "auth", "second")
        failed = await client.call_tool(
            "start_agent",
            {"tasks": [{"role": "correctness-reviewer", "prompt": "ok"}], "cwd": str(tmp_path)},
        )
        assert failed.is_error and "first" in str(failed.content)
        provider_health.clear(root, "claude")
        (root / "review.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "seats": {
                        "correctness-reviewer": {
                            "provider": "grok",
                            "model": "primary",
                            "fallbacks": [{"provider": "claude", "model": "third"}],
                        }
                    },
                }
            )
        )
        explicit_cli = await _start_and_wait(
            client, cwd=str(tmp_path), role="correctness-reviewer", provider="claude"
        )
        assert "model" not in explicit_cli and "seat_fallback" not in explicit_cli
        explicit_model = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            role="correctness-reviewer",
            provider="claude",
            provider_options={"model": "third"},
        )
        assert "seat_fallback" not in explicit_model
        monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
        (root / "review.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "seats": {
                        "correctness-reviewer": {
                            "provider": "codex",
                            "model": "native-primary",
                            "fallbacks": [{"provider": "grok", "model": "backup"}],
                        }
                    },
                }
            )
        )
        unmatched_cli = await _start_and_wait(
            client, cwd=str(tmp_path), role="correctness-reviewer", provider="claude"
        )
        assert unmatched_cli["provider"] == "claude" and "seat_fallback" not in unmatched_cli


@pytest.mark.asyncio
async def test_decision_candidate_and_batch_use_available_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"codex"}))
    _write_own_seats(
        [
            _own_seat(
                "mine", "grok", "read", fallbacks=[{"provider": "claude", "model": "backup"}]
            ),
            _own_seat(
                "native", "grok", "write", fallbacks=[{"provider": "codex", "model": "native-bak"}]
            ),
        ]
    )
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    _write_decision_key()
    decision.answers = [ChoiceAnswer("custom:role mine"), ChoiceAnswer("custom:role native")]
    provider_health.record(root, "grok", "auth")
    async with Client(mcp) as client:
        result = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "prompt": "one", "access": "read", "cwd": str(tmp_path)},
                    {"role": "check", "prompt": "two", "access": "write", "cwd": str(tmp_path)},
                ]
            },
        )
        assert not result.is_error, result.content
        first, second = cast(
            list[dict[str, object]], _payload(result.structured_content)["results"]
        )
        assert first.get("model") == "backup" and "seat_fallback" in first
        assert second.get("reason") == "native_seat" and second.get("model") == "native-bak"
        assert _payload(second["error"])["code"] == "native_seat"
        assert _payload(second["seat_fallback"])["position"] == 1
        await _finish(client, [first, second])


@pytest.mark.asyncio
async def test_image_fallback_skips_host_cli_and_hides_all_native(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"codex"}))
    root = tmp_path / "data"
    root.mkdir()
    path = root / "orchestration.json"
    image = {
        "provider": "codex",
        "model": "host-image",
        "fallbacks": [
            {"provider": "claude", "model": "other-image"},
            {"provider": "codex", "model": "another-host-image"},
        ],
    }
    write_group_seats(path, {"version": 1, "preset": "split", "image_generation": image})
    async with Client(mcp) as client:
        listing = _payload((await client.call_tool("list_members", {})).structured_content)
        images = _payload(_payload(listing["orchestration"])["image_generation"])
        status = _payload(images["image-generator"])
        assert (
            status["candidates"] == 3 and status["usable"] == 1 and status["fallback_position"] == 1
        )
        assert "fallbacks" not in status and "effort" not in status
        img_detail = _payload(
            _payload(
                (
                    await client.call_tool("list_members", {"seat": "image-generator"})
                ).structured_content
            )["seat"]
        )
        i0, i1, i2 = cast(list[dict[str, object]], img_detail["candidates"])
        assert i0["provider"] == "codex" and i0["available"] is False
        assert i1["provider"] == "claude" and i1["available"] is True
        assert i2["provider"] == "codex" and i2["available"] is False
        started = await _start_and_wait(client, cwd=str(tmp_path), seat="image-generator")
        assert started["model"] == "other-image"
        receipt = _payload(started["seat_fallback"])
        assert receipt["position"] == 1 and "host's own CLI" in str(receipt["skipped"])
        from agentnave import provider_health

        explicit_model = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "seat": "image-generator",
                        "prompt": "draw",
                        "provider_options": {"model": "explicit-image"},
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert explicit_model.is_error and "Image CLI is the host's own CLI" in str(
            explicit_model.content
        )
        provider_health.record(root, "claude", "auth")
        for mode in ("subagent", "launch", "skip"):
            write_group_seats(
                path,
                {
                    "version": 1,
                    "preset": "split",
                    "host_cli": {"codex": mode},
                    "image_generation": image,
                },
            )
            blocked = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "seat": "image-generator", "prompt": "draw"}],
                    "cwd": str(tmp_path),
                },
            )
            assert blocked.is_error and "Image CLI is the host's own CLI" in str(blocked.content)
        explicit_host = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "seat": "image-generator",
                        "provider": "codex",
                        "prompt": "draw",
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert explicit_host.is_error and "Image CLI is the host's own CLI" in str(
            explicit_host.content
        )
        provider_health.clear(root, "claude")
        image["fallbacks"] = [{"provider": "codex", "model": "another-host-image"}]
        write_group_seats(path, {"version": 1, "preset": "split", "image_generation": image})
        listing = _payload((await client.call_tool("list_members", {})).structured_content)
        assert "image_generation" not in _payload(listing["orchestration"])


@pytest.mark.asyncio
async def test_native_review_role_receipt_names_the_seat_model_and_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health

    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    root = tmp_path / "data"
    provider_health.record(root, "grok", "auth")
    path = root / "review.json"
    seat: dict[str, object] = {"provider": "codex", "model": "native-model", "effort": "high"}
    args = {"prompt": "ok", "cwd": str(tmp_path), "role": "correctness-reviewer"}
    async with Client(mcp) as client:
        path.write_text(json.dumps({"version": 1, "seats": {"correctness-reviewer": seat}}))
        native = _payload(
            (await client.call_tool("start_agent", dispatch_args(args))).structured_content
        )
        assert native["status"] == "not_started" and native["reason"] == "native_seat"
        assert native["seat"] == "review-main" and native["provider"] == "codex"
        assert native["model"] == "native-model" and native["effort"] == "high"
        assert native["message"] == _native_seat_guidance(
            Host("codex", "env"), "native-model", "high"
        )
        assert "seat_fallback" not in native and "error" not in native
        assert "Deprecated review role" in str(native.get("warnings"))
        # Review slots are strictly read-only: explicit read matches native, write is refused.
        declared_read = _payload(
            (
                await client.call_tool("start_agent", dispatch_args({**args, "access": "read"}))
            ).structured_content
        )
        assert declared_read == native
        declared_write = await client.call_tool(
            "start_agent", dispatch_args({**args, "access": "write"})
        )
        assert declared_write.is_error and "read-only" in str(declared_write.content)
        provider_health.record(root, "codex", "auth", "native-model")
        cooled = await client.call_tool("start_agent", dispatch_args(args))
        assert cooled.is_error and "native-model" in str(cooled.content)
        overridden = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    dispatch_args(
                        {**args, "provider_options": {"model": "explicit-model", "effort": "low"}}
                    ),
                )
            ).structured_content
        )
        assert overridden["reason"] == "native_seat"
        assert overridden["model"] == "explicit-model" and overridden["effort"] == "low"
        assert overridden["message"] == _native_seat_guidance(
            Host("codex", "env"), "explicit-model", "low"
        )
        provider_health.record(root, "codex", "auth", "explicit-model")
        override_cooled = await client.call_tool(
            "start_agent",
            dispatch_args(
                {**args, "provider_options": {"model": "explicit-model", "effort": "low"}}
            ),
        )
        assert override_cooled.is_error and "explicit-model" in str(override_cooled.content)
        provider_health.clear(root, "codex")
        # A named model stays within the CLI's pool, as it would for a started task.
        members: dict[str, object] = {
            "version": 1,
            "modes": {},
            "clis": {"codex": {"models": {"native-model": {}}, "allowed_models": ["native-model"]}},
        }
        (root / "members.json").write_text(json.dumps(members))
        outside = await client.call_tool(
            "start_agent", dispatch_args({**args, "provider_options": {"model": "explicit-model"}})
        )
        assert outside.is_error and "not allowed" in str(outside.content)
        (root / "members.json").unlink()
        # Nothing behind the receipt: no invocation, no saved conversation, no isolated directory.
        listed = _payload((await client.call_tool("list", {})).structured_content)
        assert listed["invocations"] == [] and listed["conversations"] == []
        dirs = _payload(
            (
                await client.call_tool(
                    "isolated_dirs", {"action": "list", "manager_session_id": "boss-1"}
                )
            ).structured_content
        )
        assert dirs["items"] == []
        # A fallback that is the host's own CLI still starts nothing; the receipt shows the switch.
        seat = {
            "provider": "grok",
            "model": "blocked",
            "fallbacks": [{"provider": "codex", "model": "native-backup"}],
        }
        path.write_text(json.dumps({"version": 1, "seats": {"correctness-reviewer": seat}}))
        fallback_native = _payload(
            (await client.call_tool("start_agent", dispatch_args(args))).structured_content
        )
        assert fallback_native["status"] == "not_started"
        assert fallback_native["reason"] == "native_seat"
        assert fallback_native["provider"] == "codex" and "effort" not in fallback_native
        assert fallback_native["model"] == "native-backup"
        assert fallback_native["message"] == _native_seat_guidance(
            Host("codex", "env"), "native-backup", None
        )
        skipped = _payload(fallback_native["seat_fallback"])
        assert skipped["position"] == 1
        assert [
            (item["provider"], item["model"])
            for item in cast(list[dict[str, object]], skipped["skipped"])
        ] == [("grok", "blocked")]
        assert _started_count((await client.call_tool("list", {})).structured_content) == 0


@pytest.mark.asyncio
async def test_an_added_image_card_dispatches_by_its_own_id_and_never_borrows_another_seat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"codex"}))

    def image(seat_id: str, role: str, provider: str, **extra: object) -> dict[str, object]:
        seat = _own_seat(seat_id, provider, "write", kind="image", role=role, **extra)
        del seat["difficulty"]
        return seat

    worker = _own_seat("worker-medium", "claude", "write", kind="worker", role="通用执行")
    anime = image(
        "s-anime1", "二次元", "codex", fallbacks=[{"provider": "claude", "model": "draw-model"}]
    )
    seats = [worker, image("image-generator", "写实", "claude"), anime]
    _write_own_seats(seats, picker="boss")
    async with Client(mcp) as client:
        start = {t.name: t for t in (await client.list_tools()).tools}["start_agent"].input_schema
        # A random image id is published like a custom card's: the seat is a free string.
        assert _seat_enums(start) in ([], [_REVIEW_SLOTS])
        listing = _payload((await client.call_tool("list_members", {})).structured_content)
        images = _payload(_payload(listing["orchestration"])["image_generation"])
        assert {key: _payload(value)["role"] for key, value in images.items()} == {
            "image-generator": "写实",
            "s-anime1": "二次元",
        }
        started = await _start_and_wait(client, cwd=str(tmp_path), seat="s-anime1")
        assert started["model"] == "draw-model" and started["access"] == "write"
        assert "host's own CLI" in str(started["seat_fallback"])
        # Only the host's own CLI left: the card is not offered, and nothing stands in for it.
        anime.pop("fallbacks")
        _write_own_seats(seats, picker="boss")
        refused = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "ok", "seat": "s-anime1"}],
                "cwd": str(tmp_path),
            },
        )
        assert refused.is_error and "worker-medium" not in str(refused.content)
        explicit = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "prompt": "ok", "seat": "s-anime1", "provider": "codex"}
                ],
                "cwd": str(tmp_path),
            },
        )
        assert explicit.is_error and "host's own CLI" in str(explicit.content)


@pytest.mark.asyncio
async def test_decision_image_fallback_skips_host_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"codex"}))
    image = _own_seat(
        "image-generator",
        "codex",
        "write",
        kind="image",
        fallbacks=[{"provider": "claude", "model": "draw-model"}],
    )
    del image["difficulty"]
    _write_own_seats([image])
    async with Client(mcp) as client:
        listing = _payload((await client.call_tool("list_members", {})).structured_content)
        images = _payload(_payload(listing["orchestration"])["image_generation"])
        seat = _payload(images["image-generator"])
        assert seat["candidates"] == 2 and seat["usable"] == 1 and seat["fallback_position"] == 1
        img_detail = _payload(
            _payload(
                (
                    await client.call_tool("list_members", {"seat": "image-generator"})
                ).structured_content
            )["seat"]
        )
        assert cast(list[dict[str, object]], img_detail["candidates"])[1]["provider"] == "claude"
        started = await _start_and_wait(client, cwd=str(tmp_path), seat="image-generator")
        assert started["model"] == "draw-model" and "host's own CLI" in str(
            started["seat_fallback"]
        )
        from agentnave import provider_health

        root = Path(os.environ["AGENTNAVE_DATA_DIR"])
        (root / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": "decision", "host_cli": {"codex": "launch"}})
        )
        explicit = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "seat": "image-generator",
                        "prompt": "image-generator",
                        "provider_options": {"model": "explicit"},
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert explicit.is_error and "Image CLI is the host's own CLI" in str(explicit.content)
        provider_health.record(root, "claude", "auth")
        exhausted = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "seat": "image-generator", "prompt": "image-generator"}
                ],
                "cwd": str(tmp_path),
            },
        )
        assert exhausted.is_error and "Image CLI is the host's own CLI" in str(exhausted.content)
        image["fallbacks"] = [{"provider": "codex", "model": "another-model"}]
        _write_own_seats([image])
        listing = _payload((await client.call_tool("list_members", {})).structured_content)
        assert _payload(listing["orchestration"]).get("custom_seats", {}) == {}


@pytest.mark.asyncio
async def test_a_user_freeze_stops_every_way_to_start_work_until_it_is_lifted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    account_dir = tmp_path / "work"
    account_dir.mkdir()
    account = {"id": "work", "provider": "claude", "label": "W", "dir": str(account_dir)}
    (root / "accounts.json").write_text(
        json.dumps({"version": 1, "accounts": [{**account, "managed": False}]})
    )
    grok = {"provider": "grok", "model": "g"}
    claude = {"provider": "claude", "model": "c"}
    (root / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {"correctness-reviewer": {**grok, "fallbacks": [claude]}},
            }
        )
    )
    _write_own_seats(
        [_own_seat("mix", "grok", "write", fallbacks=[claude, {**grok, "model": "g2"}])],
        random_candidates=True,
    )
    _write_decision_key()
    decision.result = ChoiceAnswer("custom:role mix", {"custom:role mix": 0.9}, confidence=0.9)
    named = {"provider": "claude", "prompt": "ok", "cwd": str(tmp_path)}

    async def refused(client: Client, tool: str, args: dict[str, Any]) -> str:
        response = await client.call_tool(tool, args)
        assert response.is_error, response.structured_content
        return str(response.content)

    async with Client(mcp) as client:

        async def call(tool: str, **kwargs: Any) -> dict[str, object]:
            response = await client.call_tool(tool, kwargs)
            assert not response.is_error, response.content
            return _payload(response.structured_content)

        # Times that cannot be kept are refused, never cut to fit.
        ahead = datetime.now(UTC) + timedelta(hours=1)
        for bad in (
            {},
            {"until": ahead.isoformat(), "minutes": 5},
            {"until": ahead.replace(tzinfo=None).isoformat()},
            {"until": "tomorrow"},
            {"until": (ahead - timedelta(hours=2)).isoformat()},
            {"until": (ahead + timedelta(days=8)).isoformat()},
            {"minutes": 0},
            {"minutes": 8 * 24 * 60 + 1},
        ):
            await refused(client, "set_provider_cooldown", {"provider": "grok", **bad})
        assert "not registered" in await refused(
            client, "set_provider_cooldown", {"provider": "claude", "account": "x", "minutes": 5}
        )
        assert provider_health.active(root) == {}

        # Fallback order and the random draw both leave the frozen CLI out.
        receipt = await call("set_provider_cooldown", provider="grok", until=ahead.isoformat())
        assert receipt["frozen"] == "grok CLI (all accounts)"
        reviewed = await _start_and_wait(
            client, cwd=str(tmp_path), role="correctness-reviewer", prompt="ok"
        )
        assert reviewed["provider"] == "claude"
        assert "frozen until " in str(reviewed["seat_fallback"])
        assert "clear_provider_cooldown" not in str(reviewed["seat_fallback"])
        drawn = await _start_and_wait(
            client, cwd=str(tmp_path), seat="auto", access="write", prompt="ok"
        )
        assert drawn["provider"] == "claude"
        [mix] = _seat_picks()[-1]["seats"]
        assert [(c["status"], c["by"]) for c in mix["candidates"]] == [
            ("skipped", "frozen"),
            ("first", None),
            ("skipped", "frozen"),
        ]

        # Without an account every account is out: named, default, resumed, seated and in meetings.
        await call("set_provider_cooldown", provider="claude", minutes=60)
        starts: list[dict[str, Any]] = [
            named,
            {**named, "account": "work"},
            {"session_id": "session-e2e", "prompt": "ok"},
            {"cwd": str(tmp_path), "role": "correctness-reviewer", "prompt": "ok"},
        ]
        for args in starts:
            reason = await refused(client, "start_agent", dispatch_args(args))
            assert "frozen by the user until" in reason and "cooling down" not in reason
        assert "frozen by the user" in await refused(
            client, "recommend_seat", {"task": "do", "access": "write"}
        )
        assert "frozen by the user" in await refused(
            client,
            "run_round",
            {
                "title": "M",
                "cwd": str(tmp_path),
                "members": [
                    {"id": "a", "provider": "claude", "account": "work"},
                    {"id": "b", "provider": "codex"},
                ],
                "seats": ["a"],
                "prompt": "compare",
            },
        )
        listed = await call("list_members")
        assert len(cast(list[str], listed["frozen"])) == 2
        assert "accounts" not in listed
        assert "claude" not in cast(dict[str, list[str]], listed["providers"])["task"]
        seat = _payload(_payload(listed["review"])["review-main"])
        assert seat["available"] is False and "frozen by the user" in str(seat["reason"])
        claude_detail = await call("list_members", provider="claude")
        [work] = cast(list[dict[str, object]], claude_detail["accounts"])
        assert work["available"] is False and "frozen by the user" in str(work["reason"])
        [own] = cast(list[str], claude_detail["frozen"])
        assert "clear_provider_cooldown(provider='claude')" in own

        # A narrower clear cannot lift the wider freeze, and says so.
        for narrower in ({"account": "work"}, {"model": "c"}):
            answer = await call("clear_provider_cooldown", provider="claude", **narrower)
            assert answer["cleared"] is False
            assert "frozen by the user" in str(answer["still_frozen"])
        await refused(client, "start_agent", dispatch_args(named))
        assert await call("clear_provider_cooldown", provider="claude") == {"cleared": True}
        await _start_and_wait(client, **named)

        # One account alone: the default one runs, and clearing without it leaves it frozen.
        await call("set_provider_cooldown", provider="claude", account="work", minutes=60)
        assert (await _start_and_wait(client, **named))["provider"] == "claude"
        assert "account work is frozen" in await refused(
            client, "start_agent", dispatch_args({**named, "account": "work"})
        )
        answer = await call("clear_provider_cooldown", provider="claude")
        assert answer["cleared"] is True and "account work" in str(answer["still_frozen"])
        answer = await call("clear_provider_cooldown", provider="claude", account="work")
        assert answer == {"cleared": True}


@pytest.mark.asyncio
async def test_host_cli_modes_and_group_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_agy: str
) -> None:
    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch)
    write_fake_cli(tmp_path, "agy", fake_agy)
    root = tmp_path / "data"
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    seat: dict[str, Any] = {"provider": "claude", "model": "first"}
    (root / "review.json").write_text(
        json.dumps({"version": 1, "seats": {"correctness-reviewer": seat}})
    )
    async with Client(mcp) as client:
        args = {"cwd": str(tmp_path), "role": "correctness-reviewer", "prompt": "ok"}
        native = _payload(
            (await client.call_tool("start_agent", dispatch_args(args))).structured_content
        )
        assert native["reason"] == "native_seat"
        (root / "orchestration.json").write_text(
            json.dumps({"version": 1, "host_cli": {"claude": "launch"}})
        )
        assert "Excluded providers: none." in mcp_runtime.provider_selection()
        started = await _start_and_wait(client, **args)
        assert started["provider"] == "claude"
        # A leftover manual self-exclusion no longer overrides the App's launch choice.
        monkeypatch.setenv("AGENTNAVE_EXCLUDED_PROVIDERS", "claude")
        started = await _start_and_wait(client, **args)
        assert started["provider"] == "claude"
        monkeypatch.delenv("AGENTNAVE_EXCLUDED_PROVIDERS")
        seat["provider"] = "antigravity"
        seat["model"] = "gemini-first"
        seat["fallbacks"] = [
            {"provider": "antigravity", "model": "gemini-second"},
            {"provider": "claude", "model": "next"},
        ]
        (root / "review.json").write_text(
            json.dumps({"version": 1, "seats": {"correctness-reviewer": seat}})
        )
        provider_health.record(root, "antigravity", "quota", "gemini-first")
        started = await _start_and_wait(client, **args)
        assert started["model"] == "next"
        assert _payload(started["seat_fallback"])["position"] == 2
        (root / "orchestration.json").write_text(
            json.dumps({"version": 1, "host_cli": {"claude": "skip"}})
        )
        assert "Excluded providers: claude." in mcp_runtime.provider_selection()
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        status = _payload(_payload(listed["review"])["review-main"])
        assert status["available"] is False
        assert "host's own CLI" in str(status["reason"])
        monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
        monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"codex"}))
        (root / "orchestration.json").write_text(
            json.dumps({"version": 1, "host_cli": {"codex": "skip"}})
        )
        seat.update(
            provider="codex", model="first", fallbacks=[{"provider": "claude", "model": "next"}]
        )
        (root / "review.json").write_text(
            json.dumps({"version": 1, "seats": {"correctness-reviewer": seat}})
        )
        started = await _start_and_wait(client, **args)
        assert started["provider"] == "claude"
        assert "host's own CLI" in str(started["seat_fallback"])

        # Antigravity hosts default to launching agy when orchestration.json omits antigravity,
        # while an explicit "subagent" choice turns same-CLI seats back into native seats.
        monkeypatch.setattr(mcp_runtime, "HOST", Host("antigravity", "parent"))
        monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"antigravity"}))
        (root / "provider-health.json").unlink(missing_ok=True)
        (root / "orchestration.json").write_text(json.dumps({"version": 1}))
        seat.clear()
        seat.update(provider="antigravity", model="gemini-4-carbon-low")
        (root / "review.json").write_text(
            json.dumps({"version": 1, "seats": {"correctness-reviewer": seat}})
        )
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        agy_status = _payload(_payload(listed["review"])["review-main"])
        assert agy_status.get("available", True) is True
        assert "native" not in agy_status
        started = await _start_and_wait(client, **args)
        assert started["provider"] == "antigravity"
        (root / "orchestration.json").write_text(
            json.dumps({"version": 1, "host_cli": {"antigravity": "subagent"}})
        )
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        agy_status = _payload(_payload(listed["review"])["review-main"])
        assert agy_status["native"] is True
        native = _payload(
            (await client.call_tool("start_agent", dispatch_args(args))).structured_content
        )
        assert native["reason"] == "native_seat"


@pytest.mark.asyncio
async def test_decision_random_candidates_dispatch_resume_and_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    from agentnave import provider_health, seat_fallbacks

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)

    def installed_without_grok(adapter: AdapterHooks) -> bool:
        return adapter.name != "grok"

    monkeypatch.setattr(AdapterHooks, "is_installed", installed_without_grok)
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    _write_decision_key()
    draws = iter([1, 0, 2])

    def pick_from_draws(_count: int) -> int:
        return next(draws)

    def pick_two(_count: int) -> int:
        return 2

    def forbid_random(_count: int) -> int:
        raise AssertionError("must not randomize")

    monkeypatch.setattr(seat_fallbacks, "draw_below", pick_from_draws)

    task_seat = _own_seat(
        "write-mix",
        "claude",
        "write",
        effort="high",
        fallbacks=[
            {"provider": "grok", "model": "uninstalled-g"},
            {"provider": "claude", "model": "claude-alt", "effort": "low"},
            {"provider": "codex", "model": "codex-native", "effort": "medium"},
        ],
    )
    image_seat = _own_seat(
        "image-generator",
        "claude",
        "write",
        kind="image",
        role="水彩",
        description="水彩插画",
        fallbacks=[{"provider": "claude", "model": "draw-backup"}],
    )
    del image_seat["difficulty"]
    (root / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {
                    "correctness-reviewer": {
                        "provider": "claude",
                        "model": "rev-first",
                        "fallbacks": [{"provider": "claude", "model": "rev-second"}],
                    }
                },
            }
        )
    )
    _write_own_seats([task_seat, image_seat])
    decision.result = ChoiceAnswer(
        "custom:role write-mix", {"custom:role write-mix": 0.9}, confidence=0.9
    )

    async with Client(mcp) as client:
        # Switch off (omitted): always picks the first usable choice in order, no seat_fallback.
        ordered = await _start_and_wait(
            client, cwd=str(tmp_path), seat="auto", access="write", prompt="do work"
        )
        assert ordered["model"] == "model-write-mix" and "seat_fallback" not in ordered

        # Switch on: draws only among usable choices (grok is uninstalled and skipped).
        # Available indices are [0: model-write-mix, 2: claude-alt, 3: codex-native].
        _write_own_seats([task_seat, image_seat], random_candidates=True)
        picked_alt = await _start_and_wait(
            client, cwd=str(tmp_path), seat="auto", access="write", prompt="do work"
        )
        assert picked_alt["provider"] == "claude"
        assert (picked_alt["model"], picked_alt["effort"]) == ("claude-alt", "low")
        fb_alt = _payload(picked_alt["seat_fallback"])
        assert fb_alt["position"] == 2 and fb_alt["random"] is True
        assert [item["provider"] for item in cast(list[dict[str, object]], fb_alt["skipped"])] == [
            "grok"
        ]
        assert "native" not in _payload(picked_alt["recommendation"])

        # session_id resume keeps the same-CLI fallback model & effort without re-drawing,
        # whether seat is inherited or explicitly passed with the same seat id.
        resumed = await _start_and_wait(client, session_id="session-e2e", prompt="continue")
        assert (resumed["provider"], resumed["model"], resumed["effort"]) == (
            "claude",
            "claude-alt",
            "low",
        )
        assert "seat_fallback" not in resumed
        assert "defaults_applied" not in resumed
        resumed_same = await _start_and_wait(
            client, session_id="session-e2e", seat="write-mix", prompt="continue explicit"
        )
        assert (resumed_same["provider"], resumed_same["model"], resumed_same["effort"]) == (
            "claude",
            "claude-alt",
            "low",
        )
        assert "defaults_applied" not in resumed_same

        # Switching to a different seat on resume applies the new seat's configured choice;
        # removing the historical candidate falls back to configured instead of dropping the seat.
        other_seat = _own_seat(
            "write-other",
            "claude",
            "write",
            effort="medium",
            fallbacks=[{"provider": "claude", "model": "claude-alt", "effort": "low"}],
        )
        _write_own_seats([task_seat, other_seat, image_seat], random_candidates=True)
        switched = await _start_and_wait(
            client, session_id="session-e2e", seat="write-other", prompt="switch seat"
        )
        assert (switched["model"], switched["effort"]) == ("model-write-other", "medium")
        # A resumed native session keeps its CLI: a seat of another CLI is a rejected switch,
        # before any task record exists.
        codex_seat = _own_seat("write-codex", "codex", "write")
        _write_own_seats([task_seat, other_seat, codex_seat, image_seat], random_candidates=True)
        history = _payload(
            (
                await client.call_tool(
                    "read_conversation", {"conversation_id": switched["conversation_id"]}
                )
            ).structured_content
        )
        rejected = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"prompt": "foreign seat", "session_id": "session-e2e", "seat": "write-codex"}
                ]
            },
        )
        assert rejected.is_error
        message = str(rejected.content)
        assert "cannot switch to a seat of another CLI" in message
        assert "Omit seat" in message and "choose a seat of claude" in message
        after = _payload(
            (
                await client.call_tool(
                    "read_conversation", {"conversation_id": switched["conversation_id"]}
                )
            ).structured_content
        )
        assert len(cast(list[object], after["tasks"])) == len(cast(list[object], history["tasks"]))
        unknown = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "prompt": "foreign seat",
                        "session_id": "session-unknown",
                        "provider": "claude",
                        "seat": "write-codex",
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert unknown.is_error and "choose a seat of claude" in str(unknown.content)
        trimmed_seat = _own_seat("write-other", "claude", "write", effort="high")
        _write_own_seats([task_seat, trimmed_seat, image_seat], random_candidates=True)
        dropped_hist = await _start_and_wait(client, session_id="session-e2e", prompt="continue")
        assert (dropped_hist["model"], dropped_hist["effort"]) == ("model-write-other", "high")
        assert "defaults_applied" not in dropped_hist
        _write_own_seats([task_seat, image_seat], random_candidates=True)

        # Drawing position 0 still reports random=True so boss distinguishes it from ordered pick;
        # start_agent reconciles native vs started per task when a native candidate is drawn.
        decision.answers = [
            ChoiceAnswer("custom:role write-mix", {"custom:role write-mix": 0.9}, confidence=0.9)
        ]
        monkeypatch.setattr(seat_fallbacks, "draw_below", pick_from_draws)
        batch = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "cwd": str(tmp_path),
                        "manager_session_id": "boss-1",
                        "tasks": [
                            {"role": "check", "access": "read", "prompt": "a"},
                            {"role": "check", "access": "write", "prompt": "b"},
                        ],
                    },
                )
            ).structured_content
        )
        # The read task can also use write-mix. Its first draw takes the primary model.
        b_res = _payload(cast(list[object], batch["results"])[0])
        assert b_res["access"] == "read"
        write_result = _payload(cast(list[object], batch["results"])[1])
        assert write_result["status"] == "not_started" and write_result["reason"] == "native_seat"
        assert b_res["model"] == "model-write-mix"
        assert _payload(b_res["seat_fallback"]) == {
            "position": 0,
            "random": True,
            "note": seat_fallbacks.RANDOM_CANDIDATE_NOTE,
            "skipped": [
                {
                    "provider": "grok",
                    "model": "uninstalled-g",
                    "reason": "CLI is not installed",
                }
            ],
        }
        await client.call_tool(
            "wait", {"ids": [b_res["invocation_id"]], "manager_session_id": "boss-1"}
        )

        # Drawing the native candidate (usable index 2 -> position 3: codex-native) updates
        # recommendation.native/model/effort to match the not_started native receipt.
        monkeypatch.setattr(seat_fallbacks, "draw_below", pick_two)
        native_draw = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "seat": "auto",
                                "access": "write",
                                "prompt": "native draw",
                            }
                        ],
                        "cwd": str(tmp_path),
                        "manager_session_id": "boss-1",
                    },
                )
            ).structured_content
        )
        assert native_draw["status"] == "not_started" and native_draw["reason"] == "native_seat"
        assert (native_draw["provider"], native_draw["model"], native_draw["effort"]) == (
            "codex",
            "codex-native",
            "medium",
        )
        assert _payload(native_draw["seat_fallback"])["random"] is True
        rec = _payload(native_draw["recommendation"])
        assert rec["native"] is True and rec["model"] == "codex-native"
        assert rec["effort"] == "medium"

        # Review seats and image seats stay ordered even while random_candidates is true.
        monkeypatch.setattr(seat_fallbacks, "draw_below", forbid_random)
        reviewed = await _start_and_wait(client, cwd=str(tmp_path), role="correctness-reviewer")
        assert reviewed["model"] == "rev-first" and "seat_fallback" not in reviewed
        drawn = await _start_and_wait(client, cwd=str(tmp_path), seat="image-generator")
        assert drawn["model"] == "model-image-generator" and "seat_fallback" not in drawn
        write_group_seats(
            root / "orchestration.json",
            {
                "version": 1,
                "preset": "split",
                "worker": {
                    "easy": {
                        "provider": "claude",
                        "model": "fixed-first",
                        "fallbacks": [{"provider": "claude", "model": "fixed-second"}],
                    }
                },
            },
        )
        fixed = await _start_and_wait(client, cwd=str(tmp_path), seat="worker-easy")
        assert fixed["model"] == "fixed-first" and "seat_fallback" not in fixed
        # Fixed orchestration seats still prioritize the seat's current model on resume (ADR-0038).
        write_group_seats(
            root / "orchestration.json",
            {
                "version": 1,
                "preset": "split",
                "worker": {
                    "easy": {
                        "provider": "claude",
                        "model": "fixed-updated",
                        "fallbacks": [{"provider": "claude", "model": "fixed-first"}],
                    }
                },
            },
        )
        fixed_resumed = await _start_and_wait(client, session_id="session-e2e", prompt="next")
        assert fixed_resumed["model"] == "fixed-updated"
        assert "defaults_applied" not in fixed_resumed
        write_group_seats(
            root / "orchestration.json",
            {
                "version": 1,
                "preset": "split",
                "worker": {"easy": {"provider": "claude", "model": "fixed-current"}},
            },
        )
        fixed_no_fb = await _start_and_wait(client, session_id="session-e2e", prompt="again")
        assert fixed_no_fb["model"] == "fixed-current"
        assert "defaults_applied" not in fixed_no_fb

        # The same seat rebound to another CLI still resumes this thread on its own CLI and
        # history model, whether seat is omitted or passed again with the same name.
        write_group_seats(
            root / "orchestration.json",
            {
                "version": 1,
                "preset": "split",
                "worker": {"easy": {"provider": "codex", "model": "codex-worker"}},
            },
        )
        rebound = await _start_and_wait(
            client, session_id="session-e2e", seat="worker-easy", prompt="same seat rebound"
        )
        assert (rebound["provider"], rebound["model"]) == ("claude", "fixed-current")
        rebound_inherited = await _start_and_wait(
            client, session_id="session-e2e", prompt="same seat rebound inherited"
        )
        assert (rebound_inherited["provider"], rebound_inherited["model"]) == (
            "claude",
            "fixed-current",
        )

        # All candidates unavailable: fails identically to ordered mode.
        _write_own_seats([task_seat, image_seat], random_candidates=True)
        (root / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": "decision", "host_cli": {"codex": "skip"}})
        )
        provider_health.record(root, "claude", "auth")
        exhausted = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "seat": "write-mix", "prompt": "fail"}],
                "cwd": str(tmp_path),
            },
        )
        assert exhausted.is_error and "auth" in str(exhausted.content)


@pytest.mark.asyncio
async def test_decision_random_candidates_draw_by_weight_each_time_and_keep_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    from agentnave import seat_fallbacks

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)

    def installed_claude(adapter: AdapterHooks) -> bool:
        return adapter.name == "claude"

    monkeypatch.setattr(AdapterHooks, "is_installed", installed_claude)
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    _write_decision_key()
    read_mix = _own_seat(
        "read-mix",
        "claude",
        "read",
        weight=3,
        fallbacks=[
            {"provider": "claude", "model": "alt-1"},
            {"provider": "claude", "model": "alt-2", "weight": 6},
        ],
    )
    _write_own_seats([read_mix], random_candidates=True)
    roll = 0
    totals: list[int] = []

    def fixed_roll(total: int) -> int:
        totals.append(total)
        return roll

    monkeypatch.setattr(seat_fallbacks, "draw_below", fixed_roll)

    async with Client(mcp) as client:
        # Every draw stands alone: a batch may send each task to the same candidate, as nothing
        # running is avoided.
        decision.answers = [
            ChoiceAnswer("custom:role read-mix", {"custom:role read-mix": 0.9}, confidence=0.9)
        ] * 3
        batch = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "cwd": str(tmp_path),
                        "manager_session_id": "boss-1",
                        "tasks": [{"role": "check", "access": "read", "prompt": "sleep"}] * 3,
                    },
                )
            ).structured_content
        )
        batch_results = [_payload(item) for item in cast(list[object], batch["results"])]
        assert [item["model"] for item in batch_results] == ["model-read-mix"] * 3
        assert totals == [10] * 3
        assert all(_payload(item["seat_fallback"])["random"] is True for item in batch_results)

        # The roll falls into the candidates' weights in their configured order: 0–2 is the
        # first, 3 the second, 4–9 the third.
        roll = 3
        fourth = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            seat="read-mix",
            prompt="ok",
            manager_session_id="boss-1",
        )
        assert fourth["model"] == "alt-1"
        # The receipt shows that a draw happened, never the weights or shares behind it.
        assert _payload(fourth["seat_fallback"]) == {
            "position": 1,
            "skipped": [],
            "random": True,
            "note": seat_fallbacks.RANDOM_CANDIDATE_NOTE,
        }

        # Resuming an existing thread keeps its model and never draws again.
        roll = 9
        drawn = len(totals)
        resumed = await _start_and_wait(
            client,
            session_id="session-e2e",
            prompt="resume",
            manager_session_id="boss-1",
        )
        assert resumed["model"] == "alt-1" and "seat_fallback" not in resumed
        assert len(totals) == drawn

        for item in batch_results:
            await client.call_tool("cancel", {"id": item["invocation_id"]})


@pytest.mark.asyncio
async def test_a_weighted_draw_never_passes_a_full_account_and_draws_again_on_a_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    """With a one-slot limit the file lock, not any memory of running tasks, keeps the limit: a
    full candidate is left out of the draw, and one that fills between the snapshot and its slot
    sends the thread to draw again among the rest of the seat."""
    from agentnave import account_limits, seat_fallbacks

    _ = decision
    _install_fake_claude(tmp_path, monkeypatch)
    _two_claude_accounts(tmp_path)
    _write_decision_key()
    _write_account_limits(claude=1)
    seat = _own_seat(
        "a",
        "claude",
        "read",
        account="work",
        weight=9,
        fallbacks=[{"provider": "claude", "model": "spare-model", "account": "spare"}],
    )
    _write_own_seats([seat], random_candidates=True)
    totals: list[int] = []

    def heaviest_first(total: int) -> int:
        totals.append(total)
        return 0

    monkeypatch.setattr(seat_fallbacks, "draw_below", heaviest_first)
    task = {"prompt": "ok", "cwd": str(tmp_path), "seat": "a", "manager_session_id": "boss-1"}
    held = account_limits.acquire_slot("claude", "work")
    try:
        async with Client(mcp) as client:
            # The snapshot already sees `work` full: one candidate is left and nothing is drawn.
            first = await _start_and_wait(client, **task)
            assert first["account"] == "spare" and totals == []
            assert "random" not in _payload(first["seat_fallback"])

            # The snapshot misses the full slot: the draw takes `work`, its slot refuses, and
            # the seat chooses again from a fresh snapshot.
            real_full = account_limits.full_accounts

            def racing_full(
                candidates: Iterable[tuple[str, str | None]],
            ) -> dict[tuple[str, str | None], int]:
                return {} if not totals else real_full(candidates)

            monkeypatch.setattr(account_limits, "full_accounts", racing_full)
            second = await _start_and_wait(client, **task)
            assert second["account"] == "spare" and second["model"] == "spare-model"
            assert totals == [10]
    finally:
        held.release()


def test_mcp_instructions_name_the_native_chat_id_once() -> None:
    from agentnave import t3

    for name, variable in (
        ("claude", "CLAUDE_CODE_SESSION_ID"),
        ("codex", "CODEX_THREAD_ID"),
        ("antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
        ("codebuddy", "CODEBUDDY_SESSION_ID"),
        ("workbuddy", "CODEBUDDY_SESSION_ID"),
        ("grok", "GROK_SESSION_ID"),
        ("pi", "PI_SESSION_ID"),
        ("deepseek", "DSH_SESSION_ID"),
        ("hermes", "HERMES_SESSION_ID"),
        ("zcode", "native session ID"),
    ):
        host = Host(cast(HostName, name), "env")
        ordinary = mcp_runtime.build_mcp_instructions(host)
        assert ordinary.count(variable) == 1
        assert "once and reuse it as manager_session_id" in ordinary
        assert ("look up just AgentNave's start_agent and wait" in ordinary) is (name == "codex")
        t3_active = mcp_runtime.build_mcp_instructions(host, t3_mode="main", t3_preset="split")
        t3_child = mcp_runtime.build_mcp_instructions(host, t3_mode="child")
        if name == "codex":
            assert ordinary == f"{t3_active} {wait_guidance.CODEX_EXEC_HINT}"
            assert wait_guidance.CODEX_EXEC_HINT not in t3_active
            assert t3_child == t3.T3_INACTIVE_CHILD_NOTE + t3_active
        else:
            assert wait_guidance.CODEX_EXEC_HINT not in ordinary
            assert t3_active == ordinary
            assert t3_child == t3.T3_INACTIVE_CHILD_NOTE + ordinary


def test_manager_session_id_field_names_the_native_chat_id(tmp_path: Path) -> None:
    # Antigravity does not show MCP instructions to the model, so the field says it, and the
    # schema inlines definitions and requires the ID its server cannot read for itself.
    probe = """
import asyncio, json
from mcp import Client
from agentnave.mcp_server import mcp
async def main():
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        schema = tools['start_agent'].input_schema
        field = schema['properties']['manager_session_id']
        print(json.dumps([field['description'], schema['required'], '$ref' in json.dumps(schema)]))
asyncio.run(main())
"""
    base = {key: value for key, value in os.environ.items() if key != "AGENTNAVE_HOST_SESSION_ID"}
    base |= {"AGENTNAVE_HOST": "antigravity", "AGENTNAVE_DATA_DIR": str(tmp_path)}
    for env, required in (
        (base, ["tasks", "manager_session_id"]),
        ({**base, "AGENTNAVE_HOST_SESSION_ID": "chat-1"}, ["tasks"]),
    ):
        completed = subprocess.run(
            (sys.executable, "-c", probe), env=env, capture_output=True, text=True, timeout=60
        )
        assert completed.returncode == 0, completed.stderr
        description, listed, referenced = json.loads(completed.stdout.strip().splitlines()[-1])
        assert "ANTIGRAVITY_CONVERSATION_ID" in description
        assert "instructions" not in description
        assert listed == required and referenced is False


def test_instructions_say_how_this_host_dispatches_separately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    separate = "start_agent(wait=false), then wait"
    gather_default = "one start_agent(wait=true)"
    gather_wait = "wait(gather=true)"

    def claude(entrypoint: str, **t3: Any) -> str:
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
        return mcp_runtime.build_mcp_instructions(Host("claude", "env"), **t3)

    for mode, enabled in (("decision", True), ("split", True), ("meetings", False), ("off", False)):
        (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": mode}))
        codex = mcp_runtime.build_mcp_instructions(Host("codex", "env"))
        agy_bg = mcp_runtime.build_mcp_instructions(
            Host("antigravity", "env"),
            watch_supported=lambda _name: True,
            agy_config=lambda: mcp_runtime.AgyWaitConfig(background_always=True),
        )
        grok_watch = mcp_runtime.build_mcp_instructions(
            Host("grok", "env"),
            watch_supported=lambda name: name == "grok",
        )
        grok_sync = mcp_runtime.build_mcp_instructions(
            Host("grok", "env"),
            watch_supported=lambda _name: False,
        )
        # Claude Code runs start_agent calls in turn and only sometimes turns a wait into a
        # task, so every Claude entry point shares the default dispatch/wait guide with Codex.
        for entrypoint in ("cli", "claude-desktop", "claude-vscode", "sdk-cli"):
            other = claude(entrypoint)
            assert (separate in other) is enabled
            assert (gather_default in other) is enabled
            assert (gather_wait in other) is enabled
            assert wait_guidance.CODEX_EXEC_HINT not in other
        assert (separate in codex) is enabled
        assert (gather_default in codex) is enabled
        assert (gather_wait in codex) is enabled
        assert wait_guidance.CODEX_EXEC_HINT in codex
        assert wait_guidance.CODEX_EXEC_HINT not in mcp_runtime.build_mcp_instructions(
            Host("codex", "env"), t3_mode="main"
        )
        assert wait_guidance.CODEX_EXEC_HINT not in mcp_runtime.build_mcp_instructions(
            Host("codex", "env"), t3_mode="child"
        )
        assert wait_guidance.CODEX_EXEC_HINT not in mcp_runtime.build_mcp_instructions(
            Host("codex", "env"), t3_mode="main", t3_preset="split"
        )
        assert (separate in agy_bg) is enabled
        assert (gather_wait in agy_bg) is enabled
        assert gather_default not in agy_bg
        assert wait_guidance.CODEX_EXEC_HINT not in agy_bg
        assert ("background watch command" in grok_watch) is enabled
        assert ("--gather" in grok_watch) is enabled
        assert wait_guidance.CODEX_EXEC_HINT not in grok_watch
        assert (separate in grok_sync) is enabled and (gather_default in grok_sync) is enabled
        assert wait_guidance.CODEX_EXEC_HINT not in grok_sync
        t3_main = claude("cli", t3_mode="main")
        assert (separate in t3_main) is enabled
        assert claude("cli", t3_mode="child") == t3_main
        assert "逐个收" not in claude("cli", t3_mode="main", t3_preset="split")


@pytest.mark.asyncio
async def test_discovery_stays_within_dispatch_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.core import READ_ONLY_INSTRUCTIONS
    from agentnave.t3_recommend import (
        T3_CHILD_IDENTITY_SUFFIX,
        T3_RECOMMEND_NEXT,
        T3_WRITE_NEXT,
        antigravity_delegate_next,
    )

    for mode in ("off", "split", "decision", "meetings"):
        (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": mode}))
        monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
        for host_name in ("codex", "claude"):
            host = Host(host_name, "env")
            monkeypatch.setattr(mcp_runtime, "HOST", host)
            async with Client(mcp) as client:
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert "start_agents" not in tools
            start = tools["start_agent"]
            wire = start.model_dump(by_alias=True, exclude_none=True)
            schema = json.dumps(wire["inputSchema"], ensure_ascii=False, separators=(",", ":"))
            assert len(schema.encode()) < 5000
            access = _task_schema(wire["inputSchema"])["properties"]["access"]
            assert "Git" in access["description"] and "no OS sandbox" in access["description"]
            assert "outputSchema" not in wire
            assert all(tool.output_schema is None for tool in tools.values())
            assert ('"anthropic/alwaysLoad"' in json.dumps(wire.get("_meta"))) is (
                host_name == "claude" and mode in ("split", "decision")
            )
            descriptions = [tool.description or "" for tool in tools.values()]
            assert all(len(desc) <= 2000 for desc in descriptions)
            ordinary = (
                mcp_runtime.build_mcp_instructions(host)
                + (start.description or "")
                + mcp_runtime.wait_guidance()
            )
            assert len(ordinary) < 2000
    # T3 read selection appends the delegated child's identity to the brief.
    from agentnave.t3_mcp import T3_RECOMMEND_SEAT_TOOL, t3_tool_definition

    t3_tool = t3_tool_definition(T3_RECOMMEND_SEAT_TOOL)
    for name in ("codex", "antigravity"):
        host = Host(name, "env")
        bridge = antigravity_delegate_next() if name == "antigravity" else ""
        common = (
            mcp_runtime.build_mcp_instructions(host)
            + (t3_tool.description or "")
            + T3_RECOMMEND_NEXT
            + T3_CHILD_IDENTITY_SUFFIX
            + bridge
        )
        assert len(common + " " + READ_ONLY_INSTRUCTIONS) < 2000
        assert len(common + T3_WRITE_NEXT) < 2000


def test_native_seat_guidance_by_boss_host() -> None:
    # Claude: family alias mapping (including [1m] on family aliases), omit empty effort,
    # and pinned-version [1m] unavailability.
    claude = Host("claude", "env")
    opus_msg = _native_seat_guidance(claude, "claude-opus-5-5", "high")
    assert "Agent tool" in opus_msg and "model=opus" in opus_msg and "effort=high" in opus_msg
    assert "long context" not in opus_msg and "requires [1m]" not in opus_msg
    alias_msg = _native_seat_guidance(claude, "sonnet", None)
    assert "model=sonnet" in alias_msg and "omit effort" in alias_msg
    assert "long context" not in alias_msg and "requires [1m]" not in alias_msg
    opus_1m_msg = _native_seat_guidance(claude, "  OPUS[1M] ", "high")
    assert opus_1m_msg == _native_seat_guidance(claude, "opus", "high")
    assert "model=opus" in opus_1m_msg and "effort=high" in opus_1m_msg
    assert "long context" not in opus_1m_msg and "requires [1m]" not in opus_1m_msg
    for raw, family in (
        ("opus[1m]", "opus"),
        ("sonnet[1m]", "sonnet"),
        ("haiku[1m]", "haiku"),
        ("fable[1m]", "fable"),
    ):
        msg = _native_seat_guidance(claude, raw, None)
        assert f"model={family}" in msg and "omit effort" in msg
        assert "long context" not in msg and "requires [1m]" not in msg
    none_msg = _native_seat_guidance(claude, None, None)
    assert "long context" not in none_msg and "requires [1m]" not in none_msg
    assert "alias is rejected" in none_msg
    long_ctx_msg = _native_seat_guidance(claude, "claude-sonnet-4-5[1m]", "medium")
    assert "[1m]" in long_ctx_msg and "unavailable" in long_ctx_msg
    assert "another version" in long_ctx_msg and "long context" not in long_ctx_msg
    assert "model=sonnet" not in long_ctx_msg

    # Codex: spawn_agent with model and optional reasoning_effort.
    codex = Host("codex", "env")
    codex_with_effort = _native_seat_guidance(codex, "gpt-6.1-sol", "high")
    assert "spawn_agent" in codex_with_effort
    assert "model=gpt-6.1-sol" in codex_with_effort
    assert "reasoning_effort=high" in codex_with_effort
    codex_no_effort = _native_seat_guidance(codex, "gpt-6.1-sol", None)
    assert "spawn_agent" in codex_no_effort and "model=gpt-6.1-sol" in codex_no_effort
    assert "omit reasoning_effort" in codex_no_effort and "reasoning_effort=" not in codex_no_effort

    # Antigravity: invoke_subagent only allows inherit when effort is empty.
    agy = Host("antigravity", "env")
    agy_no_effort = _native_seat_guidance(agy, "gemini-3.8-pro", None)
    assert "invoke_subagent" in agy_no_effort and 'model="inherit"' in agy_no_effort
    assert "exact current model" in agy_no_effort and "unavailable" in agy_no_effort
    agy_with_effort = _native_seat_guidance(agy, "gemini-3.8-pro", "high")
    assert "invoke_subagent" in agy_with_effort and 'model="inherit"' not in agy_with_effort
    assert "unavailable" in agy_with_effort and "effort=high" in agy_with_effort

    # Other hosts keep the generic built-in subagent guidance.
    for other in (Host("pi", "env"), Host("grok", "env"), Host()):
        msg = _native_seat_guidance(other, "m", "low")
        assert msg == "Dispatch it with the host's built-in subagent using model m, effort low."


@pytest.mark.asyncio
async def test_native_seat_receipt_uses_antigravity_host_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("antigravity", "env"))
    write_group_seats(
        tmp_path / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "host_cli": {"antigravity": "subagent"},
            "worker": {"easy": {"provider": "antigravity", "model": "gemini-3.8-pro"}},
        },
    )
    async with Client(mcp) as client:
        receipt = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "prompt": "ok", "seat": "worker-easy"}],
                        "cwd": str(tmp_path),
                    },
                )
            ).structured_content
        )
    assert receipt["status"] == "not_started" and receipt["reason"] == "native_seat"
    assert receipt["message"] == _native_seat_guidance(
        Host("antigravity", "env"), "gemini-3.8-pro", None
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("t3_main_parent")
async def test_t3_child_thread_refuses_orchestration_tools_and_keeps_readonly_and_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import t3

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")

    active_seats: dict[str, Any] = {
        "version": 1,
        "enabled": True,
        "seats": [
            {
                "id": "w1",
                "kind": "worker",
                "role": "实现",
                "description": "改代码",
                "access": "write",
                "difficulty": "easy",
                "candidates": [{"instance": "inst-1", "model": "m-1", "options": []}],
            }
        ],
    }

    # Main and child produce byte-identical instructions and list_tools across all 4 states
    # (active decision, active split/custom, inactive/off/meetings/missing, and broken t3-seats.json).
    states: tuple[tuple[str, dict[str, Any] | str | None], ...] = (
        ("decision", active_seats),
        ("split", active_seats),
        ("custom", active_seats),
        ("off", active_seats),
        ("meetings", active_seats),
        ("decision", {**active_seats, "enabled": False}),
        ("decision", None),
        ("decision", "{broken"),
    )
    async with Client(mcp) as client:
        for host_name in ("claude", "codex", "antigravity", "codebuddy", "pi"):
            monkeypatch.setattr(mcp_runtime, "HOST", Host(host_name, "env", host_name))
            for preset, seats_cfg in states:
                (tmp_path / "orchestration.json").write_text(
                    json.dumps({"version": 1, "preset": preset}), encoding="utf-8"
                )
                t3_path = tmp_path / "t3-seats.json"
                if isinstance(seats_cfg, str):
                    t3_path.write_text(seats_cfg, encoding="utf-8")
                elif seats_cfg is not None:
                    t3_path.write_text(json.dumps(seats_cfg), encoding="utf-8")
                elif t3_path.exists():
                    t3_path.unlink()

                monkeypatch.setenv("T3CODE_THREAD_ID", "thread-main-1")
                t3.reset_t3_mode_cache()
                main_inst = mcp_runtime.build_mcp_instructions(
                    mcp_runtime.HOST,
                    t3_mode=t3.current_t3_mode(mcp_runtime.HOST),
                    t3_preset=mcp_runtime.t3_active_mode(),
                )
                main_tools = [
                    tool.model_dump()
                    for tool in (await client.list_tools(cache_mode="refresh")).tools
                ]

                monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:child-1")
                t3.reset_t3_mode_cache()
                child_inst = mcp_runtime.build_mcp_instructions(
                    mcp_runtime.HOST,
                    t3_mode=t3.current_t3_mode(mcp_runtime.HOST),
                    t3_preset=mcp_runtime.t3_active_mode(),
                )
                child_tools = [
                    tool.model_dump()
                    for tool in (await client.list_tools(cache_mode="refresh")).tools
                ]
                assert child_inst == main_inst, (host_name, preset, seats_cfg)
                assert len(child_inst.encode("utf-8")) <= 3500
                assert child_tools == main_tools, (host_name, preset, seats_cfg)

        # Child thread always refuses start_agent, meetings, handoff; when T3 is active
        # (ADR-0161) recommend_seat is allowed for ordinary non-image seats/specialists but
        # allows explicit read-only reviews and refuses nested sub_boss/image/remote; when T3 is inactive recommend_seat is refused.
        monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
        monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:child-1")
        t3.reset_t3_mode_cache()
        always_refused_calls: list[tuple[str, dict[str, Any]]] = [
            ("start_agent", {"tasks": [{"role": "check", "prompt": "hi"}], "cwd": str(tmp_path)}),
            ("run_round", {"prompt": "hi"}),
            ("decide_answers", {"round_id": "r1", "decisions": {"a": "publish"}}),
            ("handoff", {}),
        ]
        for enabled in (True, False):
            (tmp_path / "orchestration.json").write_text(
                json.dumps({"version": 1, "preset": "decision"}), encoding="utf-8"
            )
            (tmp_path / "t3-seats.json").write_text(
                json.dumps({**active_seats, "enabled": enabled}), encoding="utf-8"
            )
            refused_calls = list(always_refused_calls)
            if not enabled:
                refused_calls.append(("recommend_seat", {"task": "check", "access": "read"}))
            for name, args in refused_calls:
                res = await client.call_tool(name, args)
                assert res.is_error is True, (enabled, name)
                msg = str(res.content)
                assert "T3 Code delegated child thread" in msg
                assert name in msg
            if enabled:
                rec_ok = await client.call_tool(
                    "recommend_seat",
                    {"tasks": [{"task": "check", "access": "read", "seat": "worker-easy"}]},
                )
                assert rec_ok.is_error is False
                rec_sub = await client.call_tool(
                    "recommend_seat",
                    {
                        "tasks": [
                            {
                                "task": "nested",
                                "access": "read",
                                "seat": "worker-easy",
                                "swarm_role": "sub_boss",
                            }
                        ]
                    },
                )
                assert rec_sub.is_error is True and "sub_boss" in str(rec_sub.content)

            # Read-only tools still work normally.
            listed = await client.call_tool("list", {"scope": "all"})
            assert listed.is_error is False
            members_res = await client.call_tool("list_members", {})
            assert members_res.is_error is False
            waited = await client.call_tool("wait", {"wait_seconds": 0})
            assert waited.is_error is False


def _write_t3_seats(document: dict[str, Any]) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    (root / "t3-seats.json").write_text(json.dumps(document), encoding="utf-8")


def _write_t3_cache(t3_home: Path, instance: str, payload: dict[str, Any]) -> None:
    caches = t3_home / "caches"
    caches.mkdir(parents=True, exist_ok=True)
    (caches / f"{instance}.json").write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.asyncio
async def test_t3_image_seat_keeps_its_saved_order_and_carries_the_image_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text(
        '{"version":1,"picker":"decision","random_candidates":true}'
    )

    from agentnave.t3_cache import InstanceAvailability
    from agentnave.t3_recommend import (
        T3_CHILD_IDENTITY_SUFFIX,
        T3_IMAGE_BRIEF_SUFFIX,
        T3RecommendTask,
        recommend_t3_seats,
    )
    from agentnave.t3_seats import T3SeatsFile

    candidates: list[dict[str, Any]] = [
        {"instance": "i-a", "model": "m-a", "options": []},
        {"instance": "i-b", "model": "m-b", "options": []},
    ]
    doc = T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "random_candidates": True,
            "seats": [
                {
                    "id": "art",
                    "kind": "image",
                    "role": "插画",
                    "description": "插画",
                    "access": "write",
                    "candidates": candidates,
                },
                {
                    "id": "coder",
                    "kind": "worker",
                    "role": "实现",
                    "description": "改代码",
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": candidates,
                },
            ],
        }
    )

    draws: list[int] = []

    def first_by_weight(total: int) -> int:
        draws.append(total)
        return 0

    payload = await recommend_t3_seats(
        [
            T3RecommendTask(task="draw a cat", access="write", seat="art"),
            T3RecommendTask(task="write code", access="write", seat="coder"),
        ],
        doc,
        probe_instance=lambda instance, model: InstanceAvailability(available=True),
        randrange=first_by_weight,
    )
    results = cast(list[dict[str, Any]], cast(dict[str, Any], payload)["results"])
    art, code = results
    assert [item["target"]["model"] for item in art["candidates"]] == ["m-a", "m-b"]
    assert [item["target"]["model"] for item in code["candidates"]] == ["m-a", "m-b"]
    assert draws == [2], "only the ordinary seat is drawn"
    assert art["brief_suffix"] == f"{T3_CHILD_IDENTITY_SUFFIX} {T3_IMAGE_BRIEF_SUFFIX}"
    assert code["brief_suffix"] == T3_CHILD_IDENTITY_SUFFIX

    # The decision picker's only usable writable seat takes the same path.
    only = await recommend_t3_seats(
        [T3RecommendTask(task="draw a cat", access="write")],
        doc.model_copy(update={"seats": doc.seats[:1]}),
        probe_instance=lambda instance, model: InstanceAvailability(available=True),
        randrange=first_by_weight,
    )
    alone = cast(list[dict[str, Any]], cast(dict[str, Any], only)["results"])[0]
    assert [item["target"]["model"] for item in alone["candidates"]] == ["m-a", "m-b"]
    assert cast(dict[str, Any], only)["brief_suffix"] == (
        f"{T3_CHILD_IDENTITY_SUFFIX} {T3_IMAGE_BRIEF_SUFFIX}"
    )
    assert "brief_suffix" not in alone
    assert draws == [2]


def test_legacy_t3_boss_choices_can_still_be_read() -> None:
    from agentnave.t3_seats import T3SeatsFile

    legacy = T3SeatsFile.model_validate({"version": 1, "bosses": ["codex", "grok", "pi"]})
    assert legacy.selects("codex", frozenset())
    assert legacy.selects("pi", frozenset())
    assert not legacy.selects("grok", frozenset({"grok"}))


@pytest.mark.asyncio
async def test_non_t3_connection_tools_and_schemas_are_unchanged_with_t3_seats_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import t3

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        baseline = [
            tool.model_dump() for tool in (await client.list_tools(cache_mode="refresh")).tools
        ]
        # Valid active t3-seats.json on a non-T3 connection changes nothing.
        _write_t3_seats(
            {
                "version": 1,
                "enabled": True,
                "seats": [
                    {
                        "id": "w1",
                        "kind": "custom",
                        "role": "Worker",
                        "description": "Worker",
                        "access": "write",
                        "difficulty": "easy",
                        "candidates": [{"instance": "inst-1", "model": "m-1", "options": []}],
                    }
                ],
            }
        )
        with_valid = [
            tool.model_dump() for tool in (await client.list_tools(cache_mode="refresh")).tools
        ]
        assert with_valid == baseline
        # Broken t3-seats.json on a non-T3 connection changes nothing and does not error.
        (tmp_path / "t3-seats.json").write_text("{broken", encoding="utf-8")
        with_broken = [
            tool.model_dump() for tool in (await client.list_tools(cache_mode="refresh")).tools
        ]
        assert with_broken == baseline
        listed = await client.call_tool("list_members", {})
        assert listed.is_error is False
        assert _payload(listed.structured_content).get("orchestration_error") is None


@pytest.mark.asyncio
async def test_t3_main_orchestration_recommend_list_members_refusal_and_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    import uuid
    from datetime import UTC, datetime, timedelta

    from agentnave import seat_fallbacks, t3, t3_recommend
    from agentnave.core import READ_ONLY_INSTRUCTIONS

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "agentnave"))
    t3_root = tmp_path / "t3"
    monkeypatch.setenv("T3CODE_HOME", str(t3_root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread-main-42")
    t3.reset_t3_mode_cache()
    orch_path = tmp_path / "agentnave" / "orchestration.json"

    def _write_orch(preset: str) -> None:
        orch_path.parent.mkdir(parents=True, exist_ok=True)
        orch_path.with_name("seats.json").write_text(
            json.dumps({"version": 1, "picker": "decision" if preset == "decision" else "boss"})
        )
        orch_path.write_text(json.dumps({"version": 1, "preset": preset}), encoding="utf-8")

    future_a = (
        (datetime.now(UTC) + timedelta(hours=1))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    future_b = (
        (datetime.now(UTC) + timedelta(hours=3))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    _write_t3_cache(
        t3_root,
        "inst-exhausted",
        {
            "driver": "claudeAgent",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "auth": {"status": "authenticated", "email": "never-leak@example.com"},
            "usageLimits": {
                "windows": [{"id": "five_hour", "usedPercent": 100, "resetsAt": future_a}]
            },
        },
    )
    _write_t3_cache(
        t3_root,
        "inst-exhausted-later",
        {
            "driver": "codex",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "usageLimits": {
                "windows": [{"id": "primary", "usedPercent": 100, "resetsAt": future_b}]
            },
        },
    )
    _write_t3_cache(
        t3_root,
        "inst-ok-1",
        {
            "driver": "claudeAgent",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "auth": {"status": "authenticated", "email": "ok1@example.com"},
        },
    )

    seats_doc: dict[str, Any] = {
        "version": 1,
        "enabled": True,
        "random_candidates": False,
        "seats": [
            {
                "id": "read-only",
                "kind": "explorer",
                "role": "探索",
                "description": "读代码和调研",
                "access": "read",
                "difficulty": "easy",
                "candidates": [
                    {"instance": "inst-exhausted", "model": "claude-sonnet", "options": []},
                    {
                        "instance": "inst-ok-1",
                        "model": "claude-opus",
                        "options": [{"id": "effort", "value": "high"}],
                    },
                    {"instance": "inst-unknown", "model": "codex-5", "options": []},
                ],
            },
            {
                "id": "write-a",
                "kind": "worker",
                "role": "通用实现",
                "description": "写常规代码",
                "access": "write",
                "difficulty": "easy",
                "candidates": [{"instance": "inst-ok-1", "model": "claude-sonnet", "options": []}],
            },
            {
                "id": "write-b",
                "kind": "worker",
                "role": "通用实现",
                "description": "复杂架构实现",
                "access": "write",
                "difficulty": "hard",
                "candidates": [
                    {
                        "instance": "inst-ok-2",
                        "model": "gpt-6",
                        "options": [{"id": "reasoningEffort", "value": "xhigh"}],
                    }
                ],
            },
            {
                "id": "write-dead",
                "kind": "custom",
                "role": "挂掉工位",
                "description": "全被排除",
                "access": "write",
                "difficulty": "medium",
                "candidates": [
                    {"instance": "inst-exhausted", "model": "m1", "options": []},
                    {"instance": "inst-exhausted-later", "model": "m2", "options": []},
                ],
            },
        ],
        "review": {
            "correctness-reviewer": [
                {"instance": "inst-ok-1", "model": "claude-opus", "options": []},
                {"instance": "inst-ok-2", "model": "gpt-6", "options": []},
            ],
            "security-reviewer": [
                {"instance": "inst-exhausted-later", "model": "gpt-6", "options": []},
                {"instance": "inst-exhausted", "model": "claude-opus", "options": []},
            ],
        },
    }
    _write_t3_seats(seats_doc)

    async with Client(mcp) as client:
        # 0. Missing orchestration.json, off, and meetings keep T3 inactive (ordinary tools stay).
        for inactive_preset in (None, "off", "meetings"):
            if inactive_preset is not None:
                _write_orch(inactive_preset)
            inactive_tools = {
                tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools
            }
            assert "start_agent" in inactive_tools
            assert "recommend_seat" not in inactive_tools
            ordinary_members = await client.call_tool("list_members", {})
            assert ordinary_members.is_error is False
            assert "t3_orchestration" not in cast(
                dict[str, Any], ordinary_members.structured_content
            )

        # 0b. split / parallel / custom: T3 active, boss must pass seat (seat_required without decision key),
        #     accepts fixed role names (worker-easy, explorer-easy) as well as raw seat ids.
        for boss_preset, expected_mode in (
            ("split", "split"),
            ("parallel", "split"),
            ("custom", "custom"),
        ):
            _write_orch(boss_preset)
            boss_tools = {
                tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools
            }
            assert "start_agent" not in boss_tools and "recommend_seat" in boss_tools
            boss_rec_desc = boss_tools["recommend_seat"].description or ""
            assert "Give a seat or review slot" in boss_rec_desc
            assert "list_members" not in boss_rec_desc
            boss_list_desc = boss_tools["list_members"].description or ""
            assert "meeting members" in boss_list_desc
            assert "recommend_seat without tasks" in boss_list_desc
            assert len(boss_rec_desc) <= 2000
            assert len(boss_list_desc) <= 2000
            boss_members = cast(
                dict[str, Any], (await client.call_tool("list_members", {})).structured_content
            )
            assert "t3_orchestration" not in boss_members
            empty_cases: tuple[dict[str, Any], ...] = ({}, {"tasks": []})
            for empty_args in empty_cases:
                catalog_res = await client.call_tool("recommend_seat", empty_args)
                assert catalog_res.is_error is False, catalog_res.content
                catalog_payload = cast(dict[str, Any], catalog_res.structured_content)
                assert catalog_payload["mode"] == expected_mode
                assert catalog_payload["random_candidates"] is False
                catalog_seat_ids = {
                    sid
                    for group in cast(list[dict[str, Any]], catalog_payload["seats"])
                    for sid in (
                        cast(dict[str, str], group["seats"]).values()
                        if "seats" in group
                        else [cast(str, group["seat"])]
                    )
                }
                assert catalog_seat_ids == {
                    "explorer-easy",
                    "worker-easy",
                    "worker-hard",
                    "write-dead",
                }
                review_slots = [
                    item if isinstance(item, str) else cast(dict[str, Any], item)["slot"]
                    for item in cast(list[Any], catalog_payload["review"])
                ]
                assert review_slots == [
                    "review-main",
                    "review-quick",
                    "review-verify",
                ]
                assert "results" not in catalog_payload
                assert "Nothing was started" in str(catalog_payload["next"])
                assert "tasks" in str(catalog_payload["next"])
            too_many = await client.call_tool(
                "recommend_seat",
                {
                    "tasks": [
                        {"task": f"t{i}", "access": "write", "seat": "worker-easy"}
                        for i in range(9)
                    ]
                },
            )
            assert too_many.is_error is True
            missing_seat = await client.call_tool(
                "recommend_seat", {"tasks": [{"task": "implement feature", "access": "write"}]}
            )
            assert missing_seat.is_error is True
            missing_msg = str(missing_seat.content)
            assert "seat_required" in missing_msg
            assert "worker-easy" in missing_msg and "写常规代码" in missing_msg
            assert "worker-hard" in missing_msg and "复杂架构实现" in missing_msg
            assert decision.batches == [] and decision.calls == []
        # Fixed role name (worker-easy) and raw id (write-a) both resolve and return canonical worker-easy.
        _write_orch("split")
        fixed_res = await client.call_tool(
            "recommend_seat",
            {
                "tasks": [
                    {"task": "small fix", "access": "write", "seat": "worker-easy"},
                    {"task": "small fix by id", "access": "write", "seat": "write-a"},
                ]
            },
        )
        assert fixed_res.is_error is False, fixed_res.content
        fixed_items = cast(
            list[dict[str, Any]], cast(dict[str, Any], fixed_res.structured_content)["results"]
        )
        assert [item["seat"] for item in fixed_items] == ["worker-easy", "worker-easy"]
        fixed_next = cast(str, cast(dict[str, Any], fixed_res.structured_content)["next"])
        assert "acp-mcp-call" not in fixed_next
        # Antigravity gets the platform-specific conditional direct/ACP stdin bridge hint even when
        # T3_WRITE_NEXT (or T3_STAGED_NEXT) is also appended.
        monkeypatch.setattr(mcp_runtime, "HOST", Host("antigravity", "env", "antigravity"))
        agy_res = await client.call_tool(
            "recommend_seat",
            {"tasks": [{"task": "small fix", "access": "write", "seat": "worker-easy"}]},
        )
        assert agy_res.is_error is False, agy_res.content
        agy_next = cast(str, cast(dict[str, Any], agy_res.structured_content)["next"])
        assert agy_next.startswith(fixed_next)
        assert t3_recommend.T3_WRITE_NEXT in fixed_next
        assert agy_next.endswith(t3_recommend.antigravity_delegate_next())
        assert "delegate_task -" in agy_next
        monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
        unknown_fixed = await client.call_tool(
            "recommend_seat",
            {"tasks": [{"task": "web lookup", "access": "read", "seat": "explorer-web-hard"}]},
        )
        assert unknown_fixed.is_error is True
        assert "explorer-easy" in str(unknown_fixed.content)
        assert "worker-easy" in str(unknown_fixed.content)

        # 1. ChoiceAnswer mode: list_tools hides start_agent and publishes decision T3 tools.
        _write_orch("decision")
        tools = {tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools}
        assert "start_agent" not in tools and "start_agents" not in tools
        assert "recommend_seat" in tools and "list_members" in tools
        assert "tasks" in tools["recommend_seat"].input_schema["properties"]
        assert "decision-model selection" in (tools["recommend_seat"].description or "")
        assert tools["list_members"].description == boss_tools["list_members"].description
        assert len(tools["recommend_seat"].description or "") <= 2000
        assert len(tools["list_members"].description or "") <= 2000

        # 1b. A configured image seat swaps the image sentence in the published description.
        _write_t3_seats(
            {
                **seats_doc,
                "seats": [
                    *seats_doc["seats"],
                    {
                        "id": "artist",
                        "kind": "image",
                        "role": "插画",
                        "description": "插画",
                        "access": "write",
                        "candidates": [{"instance": "inst-ok-1", "model": "claude-opus"}],
                    },
                ],
            }
        )
        image_tools = {
            tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools
        }
        image_desc = image_tools["recommend_seat"].description or ""
        assert len(image_desc) < 600
        _write_t3_seats(seats_doc)

        # 2. start_agent refused by name with guidance (including resume hint).
        dispatch_refusals: list[tuple[str, dict[str, Any]]] = [
            ("start_agent", {"tasks": [{"role": "check", "prompt": "hi"}], "cwd": str(tmp_path)}),
            ("start_agent", {"tasks": [{"prompt": "hi", "session_id": "old-sess"}]}),
        ]
        for name, args in dispatch_refusals:
            res = await client.call_tool(name, args)
            assert res.is_error is True
            msg = str(res.content)
            assert "recommend_seat" in msg and "delegate_task" in msg and "handoff" in msg

        # 3. list_members lists meeting members only (no T3 seats); recommend_seat() without tasks
        #    returns T3 seats and review roles (no auth email, no decision model call).
        members_res = await client.call_tool("list_members", {})
        assert members_res.is_error is False
        members_payload = cast(dict[str, Any], members_res.structured_content)
        assert "t3_orchestration" not in members_payload
        catalog_res = await client.call_tool("recommend_seat", {})
        assert catalog_res.is_error is False
        catalog_raw = json.dumps(catalog_res.structured_content)
        assert "never-leak@example.com" not in catalog_raw
        assert "ok1@example.com" not in catalog_raw
        t3_cat = cast(dict[str, Any], catalog_res.structured_content)
        assert t3_cat["mode"] == "split" and t3_cat["picker"] == "decision"
        assert t3_cat["random_candidates"] is False
        t3_cat_seat_ids = {
            sid
            for group in cast(list[dict[str, Any]], t3_cat["seats"])
            for sid in (
                cast(dict[str, str], group["seats"]).values()
                if "seats" in group
                else [cast(str, group["seat"])]
            )
        }
        assert t3_cat_seat_ids == {
            "explorer-easy",
            "worker-easy",
            "worker-hard",
            "write-dead",
        }
        dead_group = next(
            group
            for group in cast(list[dict[str, Any]], t3_cat["seats"])
            if "write-dead" in cast(dict[str, str], group.get("seats", {})).values()
        )
        assert "unavailable" in dead_group and "medium" in dead_group["unavailable"]
        review_by_slot = {
            (item if isinstance(item, str) else cast(dict[str, Any], item)["slot"]): item
            for item in cast(list[Any], t3_cat["review"])
        }
        assert set(review_by_slot) == {"review-main", "review-quick", "review-verify"}
        assert review_by_slot["review-main"] == "review-main"
        assert review_by_slot["review-quick"] == "review-quick"
        assert cast(dict[str, Any], review_by_slot["review-verify"])["available"] is False
        assert "clientRequestId" not in catalog_raw
        assert decision.batches == [] and decision.calls == []

        # 4. Named seat works WITHOUT decision key; legacy {task, access} works as 1 item.
        long_task = "检查" * 50
        legacy_res = await client.call_tool(
            "recommend_seat",
            {
                "task": long_task,
                "access": "read",
                "seat": "explorer-easy",
                "manager_session_id": "boss-1",
            },
        )
        assert legacy_res.is_error is False, legacy_res.content
        legacy_payload = cast(dict[str, Any], legacy_res.structured_content)
        legacy_items = cast(list[dict[str, Any]], legacy_payload["results"])
        assert len(legacy_items) == 1
        item0 = legacy_items[0]
        assert len(str(item0["task"])) <= 80 and str(item0["task"]).endswith("…")
        assert item0["status"] == "selected"
        assert item0["seat"] == "explorer-easy" and item0["role"] == "探索"
        assert item0["difficulty"] == "easy"
        assert "brief_suffix" not in item0
        assert (
            legacy_payload["brief_suffix"]
            == f"{t3_recommend.T3_CHILD_ZH} {t3_recommend.READ_ONLY_ZH}"
        )
        assert legacy_payload["brief_suffix"].startswith(TASK_SEPARATOR + "T3 员工")
        assert (
            "不提交、不推送" in legacy_payload["brief_suffix"]
            and "缓存和临时文件" in legacy_payload["brief_suffix"]
        )
        assert "keeping the separator" in legacy_payload["next"]
        uuid.UUID(str(item0["clientRequestId"]))
        # Exhausted candidate was filtered; options: {} is preserved verbatim on the 2nd usable one.
        assert item0["candidates"] == [
            {
                "target": {
                    "providerInstanceId": "inst-ok-1",
                    "model": "claude-opus",
                    "options": {"effort": "high"},
                }
            },
            {
                "target": {
                    "providerInstanceId": "inst-unknown",
                    "model": "codex-5",
                    "options": {},
                }
            },
        ]
        next_text = str(legacy_payload["next"])
        for needle in (
            "delegate_task",
            "clientRequestId",
            "brief_suffix",
        ):
            assert needle in next_text
        assert decision.batches == [] and decision.calls == []

        # 5. Missing decision key when >=2 usable seats -> error lists usable seat names and seat hint.
        no_key = await client.call_tool(
            "recommend_seat", {"tasks": [{"task": "implement feature", "access": "write"}]}
        )
        assert no_key.is_error is True
        no_key_msg = str(no_key.content)
        assert "no_key" in no_key_msg
        assert "worker-easy" in no_key_msg and "worker-hard" in no_key_msg
        assert "write-dead" not in no_key_msg  # excluded before decision model
        assert "explicit seat" in no_key_msg

        # 6. With decision key: mixed batch (auto write + explicit review + unavailable review).
        _write_decision_key()
        decision.answers = [
            ChoiceAnswer("general:worker", {"general:worker": 0.9, "general:explorer": 0.1}, 0.9)
        ]
        batch_res = await client.call_tool(
            "recommend_seat",
            {
                "tasks": [
                    {"task": "refactor core", "access": "write"},
                    {"task": "review diff", "access": "read", "seat": "correctness-reviewer"},
                    {"task": "security audit", "access": "read", "seat": "security-reviewer"},
                ]
            },
        )
        assert batch_res.is_error is False, batch_res.content
        batch_payload = cast(dict[str, Any], batch_res.structured_content)
        r0, r1, r2 = cast(list[dict[str, Any]], batch_payload["results"])
        assert r0["status"] == "selected" and r0["seat"] == "worker-hard"
        assert r0["brief_suffix"] == t3_recommend.T3_CHILD_IDENTITY_SUFFIX
        assert r1["status"] == "selected" and r1["seat"] == "review-main"
        assert "Deprecated review role" in str(r1.get("note"))
        assert r1["brief_suffix"] == (
            f"{t3_recommend.T3_CHILD_IDENTITY_SUFFIX} {READ_ONLY_INSTRUCTIONS}"
        )
        assert r1["candidates"][0]["target"]["options"] == {}
        assert r2["status"] == "unavailable" and r2["seat"] == "review-verify"
        assert r2["earliest_reset_at"] == future_a  # earliest of future_a and future_b
        # Both usable directions appear once (write-dead excluded).
        assert len(decision.batches) == 1
        assert set(decision.batches[0][0][1]) == {"general:explorer", "general:worker"}

        # 7. Unconfigured review slot -> not_configured error; access mismatch.
        _write_t3_seats({**seats_doc, "review": {}})
        unconf_rev = await client.call_tool(
            "recommend_seat",
            {"tasks": [{"task": "check perf", "access": "read", "seat": "review-verify"}]},
        )
        assert unconf_rev.is_error is True and "not_configured" in str(unconf_rev.content)
        _write_t3_seats(seats_doc)
        bad_access = await client.call_tool(
            "recommend_seat",
            {"tasks": [{"task": "edit", "access": "write", "seat": "review-main"}]},
        )
        assert bad_access.is_error is True and "read-only" in str(bad_access.content)
        bad_seat_access = await client.call_tool(
            "recommend_seat",
            {"tasks": [{"task": "edit", "access": "write", "seat": "read-only"}]},
        )
        assert not bad_seat_access.is_error
        # Explicit non-image writable seat with access='read' is accepted as staged read->write.
        staged_explicit = await client.call_tool(
            "recommend_seat",
            {
                "tasks": [
                    {
                        "task": "investigate bug",
                        "access": "read",
                        "seat": "write-a",
                        "may_implement": True,
                    }
                ]
            },
        )
        assert staged_explicit.is_error is False, staged_explicit.content
        staged_payload = cast(dict[str, Any], staged_explicit.structured_content)
        staged_item = cast(list[dict[str, Any]], staged_payload["results"])[0]
        assert staged_item["seat"] == "worker-easy"
        assert "brief_suffix" not in staged_item
        assert staged_payload["brief_suffix"] == (
            f"{t3_recommend.T3_CHILD_IDENTITY_SUFFIX} "
            f"{t3_recommend.T3_STAGED_READ_ONLY_INSTRUCTIONS}"
        )
        assert t3_recommend.T3_STAGED_NEXT in str(staged_payload["next"])
        assert t3_recommend.T3_WRITE_NEXT in str(staged_payload["next"])

        # 8. random_candidates=False keeps saved order without dedup across batch items.
        ordered_res = await client.call_tool(
            "recommend_seat",
            {
                "tasks": [
                    {"task": "r1", "access": "read", "seat": "correctness-reviewer"},
                    {"task": "r2", "access": "read", "seat": "correctness-reviewer"},
                ]
            },
        )
        assert ordered_res.is_error is False
        ordered_items = cast(
            list[dict[str, Any]], cast(dict[str, Any], ordered_res.structured_content)["results"]
        )
        assert (
            ordered_items[0]["candidates"][0]["target"]["providerInstanceId"]
            == ordered_items[1]["candidates"][0]["target"]["providerInstanceId"]
            == "inst-ok-1"
        )

        # 9. random_candidates=True draws a task seat's whole order by weight, each item on its
        # own, so two items may both lead with the same candidate; review roles keep their order.
        two_usable: list[dict[str, Any]] = [
            {"instance": "inst-ok-1", "model": "claude-opus", "options": []},
            {"instance": "inst-ok-2", "model": "gpt-6", "options": [], "weight": 3},
        ]
        task_seats = cast(list[dict[str, Any]], seats_doc["seats"])
        random_doc: dict[str, Any] = {
            **seats_doc,
            "random_candidates": False,
            "seats": [
                {**seat, "candidates": two_usable} if seat["id"] == "read-only" else seat
                for seat in task_seats
            ],
        }
        orch_path.with_name("seats.json").write_text(
            '{"version":1,"picker":"boss","random_candidates":true}'
        )
        _write_t3_seats(random_doc)
        rolls = [0, 0, 1]
        totals: list[int] = []

        def next_roll(total: int) -> int:
            totals.append(total)
            return rolls.pop(0)

        monkeypatch.setattr(seat_fallbacks, "draw_below", next_roll)
        rand_res = await client.call_tool(
            "recommend_seat",
            {
                "tasks": [
                    {"task": "r1", "access": "read", "seat": "correctness-reviewer"},
                    {"task": "r2", "access": "read", "seat": "correctness-reviewer"},
                    {"task": "t1", "access": "read", "seat": "read-only"},
                    {"task": "t2", "access": "read", "seat": "read-only"},
                    {"task": "t3", "access": "read", "seat": "read-only"},
                ]
            },
        )
        assert rand_res.is_error is False, rand_res.content
        rand_items = cast(
            list[dict[str, Any]], cast(dict[str, Any], rand_res.structured_content)["results"]
        )
        orders = [
            [c["target"]["providerInstanceId"] for c in item["candidates"]] for item in rand_items
        ]
        # Rolls 0 of 4 land on the weight-1 candidate twice in a row; roll 1 on the weight-3 one.
        assert orders == [
            ["inst-ok-1", "inst-ok-2"],
            ["inst-ok-1", "inst-ok-2"],
            ["inst-ok-1", "inst-ok-2"],
            ["inst-ok-1", "inst-ok-2"],
            ["inst-ok-2", "inst-ok-1"],
        ]
        assert totals == [4, 4, 4]
        assert all("weight" not in json.dumps(item) for item in rand_items)

        # 10. Broken t3-seats.json on T3 main thread reports clear errors on recommend/start/list_members.
        (tmp_path / "agentnave" / "t3-seats.json").write_text("{broken", encoding="utf-8")
        broken_rec = await client.call_tool(
            "recommend_seat", {"tasks": [{"task": "x", "access": "read"}]}
        )
        assert broken_rec.is_error is True and "config_error" in str(broken_rec.content)
        broken_start = await client.call_tool(
            "start_agent", {"tasks": [{"role": "check", "prompt": "x"}], "cwd": str(tmp_path)}
        )
        assert broken_start.is_error is True and "t3-seats.json" in str(broken_start.content)
        broken_members = await client.call_tool("list_members", {})
        assert broken_members.is_error is False
        assert "t3-seats.json" in str(
            cast(dict[str, Any], broken_members.structured_content).get("orchestration_error")
        )

        # 11. Toggling enabled=False dynamically restores ordinary tools on the next list_tools.
        _write_t3_seats({**seats_doc, "enabled": False})
        restored_boss = {
            tool.name for tool in (await client.list_tools(cache_mode="refresh")).tools
        }
        assert "start_agent" in restored_boss and "recommend_seat" not in restored_boss
        orch_path.with_name("seats.json").write_text('{"version":1,"picker":"decision"}')
        restored_decision = {
            tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools
        }
        assert "start_agent" in restored_decision and "recommend_seat" in restored_decision
        assert "tasks" not in restored_decision["recommend_seat"].input_schema["properties"]
        _write_orch("split")
        restored_split = {
            tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools
        }
        assert "start_agent" in restored_split and "recommend_seat" not in restored_split
        _write_orch("decision")

        # 12. T3 main threads wait in the background even with T3 orchestration off.
        _write_t3_seats({**seats_doc, "enabled": False})
        _install_fake_claude(tmp_path, monkeypatch)
        round_res = await client.call_tool(
            "run_round",
            {
                "title": "T3 Meeting",
                "cwd": str(tmp_path),
                "members": [
                    {"id": "a", "provider": "claude"},
                    {"id": "b", "provider": "claude"},
                ],
                "seats": ["a"],
                "prompt": "SLEEP",
            },
        )
        assert round_res.is_error is False, round_res.content
        round_payload = cast(dict[str, Any], round_res.structured_content)
        # Windows keeps the normal wait.
        waits_in_background = sys.platform != "win32"
        next_text = str(round_payload["next"])
        assert ("-I -m agentnave.inbox_watch" in next_text) is waits_in_background
        assert ("background terminal" in next_text) is waits_in_background
        await client.call_tool("cancel", {"id": round_payload["round"]["round_id"]})


@pytest.mark.asyncio
async def test_run_round_meeting_seat_fallbacks_and_t3_list_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from agentnave import provider_health
    from agentnave.adapters import codex as codex_adapter

    monkeypatch.setattr(codex_adapter, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex_adapter, "_WINDOWS_DESKTOP_CODEX_PATHS", ())

    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    claude_work = tmp_path / "claude-work"
    claude_default = tmp_path / "claude-default"
    claude_work.mkdir()
    claude_default.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_default))

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    write_fake_cli(
        fake_bin,
        "claude",
        "import json, os, sys\n"
        'if "--version" in sys.argv: print("1.0.0"); sys.exit(0)\n'
        f"{CLAUDE_SESSION}"
        'if "stream-json" in sys.argv:\n'
        '    print(json.dumps({"type": "result", "subtype": "success", "is_error": False,\n'
        '                      "session_id": session, "result": os.environ["CLAUDE_CONFIG_DIR"]}))\n'
        "else:\n"
        '    print(os.environ["CLAUDE_CONFIG_DIR"])\n',
    )
    write_fake_cli(
        fake_bin,
        "codex",
        "import json, sys\n"
        'if "--version" in sys.argv: print("1.0.0"); sys.exit(0)\n'
        "def out(v):\n"
        "    sys.stdout.write(json.dumps(v) + '\\n')\n"
        "    sys.stdout.flush()\n"
        'if len(sys.argv) > 1 and sys.argv[1] == "exec":\n'
        '    out({"type": "thread.started", "thread_id": "thr-1"})\n'
        '    out({"type": "item.completed", "item": {"type": "agent_message", "text": "from-codex"}})\n'
        '    out({"type": "turn.completed"})\n'
        "    sys.exit(0)\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        '    method = msg.get("method")\n'
        '    if method == "initialize":\n'
        '        out({"id": msg["id"], "result": {}})\n'
        '    elif method == "thread/start":\n'
        '        out({"method": "thread/started", "params": {"thread": {"id": "thr-1"}}})\n'
        '        out({"id": msg["id"], "result": {"thread": {"id": "thr-1"}}})\n'
        '    elif method == "thread/archive":\n'
        '        out({"id": msg["id"], "result": {}})\n'
        '    elif method == "turn/start":\n'
        '        out({"id": msg["id"], "result": {"turn": {"id": "turn-1"}}})\n'
        '        out({"method": "turn/started", "params": {"threadId": "thr-1", "turn": {"id": "turn-1"}}})\n'
        '        out({"method": "item/completed", "params": {"threadId": "thr-1", "turnId": "turn-1", "item": {"type": "agentMessage", "id": "m1", "text": "from-codex"}}})\n'
        '        out({"method": "turn/completed", "params": {"threadId": "thr-1", "turn": {"id": "turn-1", "status": "completed", "items": []}}})\n',
    )

    real_which = shutil.which

    def _which(name: str, **_kw: object) -> str | None:
        return real_which(name, path=str(fake_bin))

    def _installed(adapter: AdapterHooks) -> bool:
        return adapter.name != "grok"

    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr("agentnave.adapters.base.shutil.which", _which)
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)

    (root / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "工作",
                        "dir": str(claude_work),
                        "managed": False,
                    }
                ],
            }
        )
    )
    (root / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {"models": {"opus": {"efforts": ["high"]}}},
                    "codex": {"models": {"gpt-6": {}}},
                    "grok": {"models": {"grok-3": {}}},
                },
                "modes": {
                    "discussion": {
                        "claude": {"models": ["opus"], "default": "opus"},
                        "codex": {"models": ["gpt-6"], "default": "gpt-6"},
                        "grok": {"models": ["grok-3"], "default": "grok-3"},
                    }
                },
            }
        )
    )
    (root / "settings.json").write_text(
        json.dumps({"version": 1, "account_concurrency": {"claude": 1}})
    )
    (root / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "decision",
                "meeting": {
                    "count": 2,
                    "seats": [
                        {
                            "provider": "grok",
                            "fallbacks": [
                                {"provider": "claude", "account": "work"},
                                {"provider": "codex"},
                            ],
                        },
                        {
                            "provider": "claude",
                            "account": "work",
                            "fallbacks": [{"provider": "claude"}, {"provider": "codex"}],
                        },
                    ],
                },
            }
        )
    )
    # T3 seats disabled initially; host is ordinary codex -> test run_round batch fallback + cooldown.
    async with Client(mcp) as client:
        # 1. Duplicate (provider, account) in fallbacks is rejected by input schema validator.
        dup = await client.call_tool(
            "run_round",
            {
                "title": "Dup",
                "cwd": str(tmp_path),
                "members": [
                    {
                        "id": "a",
                        "provider": "claude",
                        "account": "work",
                        "fallbacks": [{"provider": "claude", "account": "work"}],
                    },
                    {"id": "b", "provider": "codex"},
                ],
            },
        )
        assert dup.is_error

        # 2. Seat 'a': grok uninstalled -> claude@work (consumes its 1 concurrent slot!).
        #    Seat 'b': claude@work (slot now taken by 'a' in the same batch!) -> claude (default).
        #    Seat 'c': explicit model suppresses fallback even while codex is cooling down.
        provider_health.record(root, "codex", "quota")
        opened = await client.call_tool(
            "run_round",
            {
                "title": "Meeting Fallback",
                "cwd": str(tmp_path),
                "members": [
                    {
                        "id": "a",
                        "provider": "grok",
                        "fallbacks": [
                            {"provider": "claude", "account": "work"},
                            {"provider": "codex"},
                        ],
                    },
                    {
                        "id": "b",
                        "provider": "claude",
                        "account": "work",
                        "fallbacks": [{"provider": "claude"}, {"provider": "codex"}],
                    },
                    {
                        "id": "c",
                        "provider": "codex",
                        "provider_options": {"model": "gpt-6"},
                        "fallbacks": [{"provider": "claude"}],
                    },
                ],
            },
        )
        provider_health.clear(root, "codex")
        assert not opened.is_error, opened.content
        content = _payload(opened.structured_content)
        members = [cast(dict[str, Any], item) for item in cast(list[object], content["members"])]
        assert (members[0]["provider"], members[0].get("account"), members[0]["model"]) == (
            "claude",
            "work",
            "opus",
        )
        fb0 = cast(dict[str, Any], members[0]["seat_fallback"])
        skipped0 = cast(list[dict[str, Any]], fb0["skipped"])
        assert fb0["position"] == 1
        assert skipped0[0]["provider"] == "grok"
        assert (members[1]["provider"], members[1].get("account"), members[1]["model"]) == (
            "claude",
            None,
            "opus",
        )
        fb1 = cast(dict[str, Any], members[1]["seat_fallback"])
        skipped1 = cast(list[dict[str, Any]], fb1["skipped"])
        assert fb1["position"] == 1
        assert "concurrency limit" in str(skipped1[0]["reason"])
        assert members[2]["provider"] == "codex" and "seat_fallback" not in members[2]

        # Run a round on seat 'a' to verify it uses claude@work cleanly, then round 2 resumes same seat.
        r1 = await client.call_tool(
            "run_round",
            {
                "group_id": content["group_id"],
                "seats": ["a"],
                "prompt": "round 1",
                "wait": True,
            },
        )
        assert not r1.is_error, r1.content
        r2 = await client.call_tool(
            "run_round",
            {
                "group_id": content["group_id"],
                "seats": ["a"],
                "prompt": "round 2",
                "wait": True,
            },
        )
        assert not r2.is_error, r2.content
        first_seat = cast(dict[str, Any], r1.structured_content)["wait"]["rounds"][0]["seats"][0]
        resumed_seat = cast(dict[str, Any], r2.structured_content)["wait"]["rounds"][0]["seats"][0]
        assert first_seat["session_id"] == resumed_seat["session_id"]

        # Omitting members and seats opens the App's meeting seats and runs every seat at once;
        # ids follow each configured primary CLI even when a fallback runs the seat.
        app_opened = await client.call_tool(
            "run_round",
            {"title": "App Seats", "cwd": str(tmp_path), "prompt": "everyone", "wait": True},
        )
        assert not app_opened.is_error, app_opened.content
        app_payload = _payload(app_opened.structured_content)
        app_members = [
            cast(dict[str, Any], item) for item in cast(list[object], app_payload["members"])
        ]
        assert [(m["id"], m["provider"], m.get("account")) for m in app_members] == [
            ("grok", "claude", "work"),
            ("claude", "claude", None),
        ]
        assert all(m["defaults_applied"][0] == "members (App meeting seats)" for m in app_members)
        assert cast(dict[str, Any], app_payload["wait"])["all_finished"] is True
        [app_round] = cast(dict[str, Any], app_payload["wait"])["rounds"]
        assert [seat["status"] for seat in app_round["seats"]] == ["succeeded", "succeeded"]
        new_sessions = {seat["session_id"] for seat in app_round["seats"]}
        assert len(new_sessions) == 2 and first_seat["session_id"] not in new_sessions
        assert [run["seat_id"] for run in cast(dict[str, Any], app_payload["round"])["seats"]] == [
            "grok",
            "claude",
        ]
        # Explicit members, an existing meeting and seats=[] keep posting a remark.
        remark_members = [{"id": "x", "provider": "codex"}, {"id": "y", "provider": "claude"}]
        remark = _payload(
            (
                await client.call_tool(
                    "run_round",
                    {
                        "title": "Remark",
                        "cwd": str(tmp_path),
                        "members": remark_members,
                        "prompt": "note",
                    },
                )
            ).structured_content
        )
        assert "round" not in remark
        assert cast(list[dict[str, Any]], remark["entries"])[0]["kind"] == "host"
        continue_calls: list[dict[str, Any]] = [
            {"group_id": app_payload["group_id"], "prompt": "note"},
            {"group_id": app_payload["group_id"], "prompt": "note", "seats": []},
        ]
        for arguments in continue_calls:
            continued = _payload(
                (await client.call_tool("run_round", arguments)).structured_content
            )
            assert "round" not in continued
            assert cast(list[dict[str, Any]], continued["entries"])[0]["kind"] == "host"
        no_members = await client.call_tool(
            "run_round", {"title": "Empty", "cwd": str(tmp_path), "prompt": "x", "seats": []}
        )
        assert no_members.is_error and "needs title and members" in str(no_members.content)

        # Ids number repeated primary CLIs; unset seats auto-fill from usable discussion members (ADR-0151 §3).
        saved_roles = (root / "orchestration.json").read_text()
        roles_doc = json.loads(saved_roles)
        roles_doc["meeting"] = {
            "count": 4,
            "seats": [
                {"provider": "claude", "fallbacks": [{"provider": "codex"}]},
                None,
                {"provider": "claude", "account": "ghost"},
                {
                    "provider": "claude",
                    "account": "ghost",
                    "fallbacks": [{"provider": "claude", "account": "work"}],
                },
            ],
        }
        (root / "orchestration.json").write_text(json.dumps(roles_doc))
        partial = await client.call_tool(
            "run_round", {"title": "Partial", "cwd": str(tmp_path), "prompt": "x"}
        )
        assert not partial.is_error, partial.content
        partial_payload = _payload(partial.structured_content)
        partial_members = cast(list[dict[str, Any]], partial_payload["members"])
        assert len(partial_members) == 4
        assert [m["id"] for m in partial_members[:2]] == ["claude", "claude-2"]
        assert all(
            "seat (auto-filled from discussion members)" in cast(list[str], m["defaults_applied"])
            for m in partial_members[2:]
        )
        assert partial_members[2]["provider"] == "codex"
        await client.call_tool(
            "cancel", {"id": cast(dict[str, Any], partial_payload["round"])["round_id"]}
        )

        # When a configured seat falls back to a concurrency-limited provider (claude=1),
        # autofill deducts the fallback's concurrency bucket instead of colliding on claude.
        roles_doc["meeting"] = {
            "count": 2,
            "seats": [
                {"provider": "grok", "fallbacks": [{"provider": "claude"}]},
                None,
            ],
        }
        (root / "orchestration.json").write_text(json.dumps(roles_doc))
        fb_autofill = await client.call_tool(
            "run_round", {"title": "FallbackAutofill", "cwd": str(tmp_path), "prompt": "x"}
        )
        assert not fb_autofill.is_error, fb_autofill.content
        fb_payload = _payload(fb_autofill.structured_content)
        fb_members = cast(list[dict[str, Any]], fb_payload["members"])
        assert [(m["id"], m["provider"]) for m in fb_members] == [
            ("grok", "claude"),
            ("codex", "codex"),
        ]
        await client.call_tool(
            "cancel", {"id": cast(dict[str, Any], fb_payload["round"])["round_id"]}
        )

        # All-unset meeting with count=2 auto-fills both seats from usable discussion members.
        roles_doc["meeting"] = {"count": 2, "seats": [None, None]}
        (root / "orchestration.json").write_text(json.dumps(roles_doc))
        all_unset = await client.call_tool(
            "run_round", {"title": "AllUnset", "cwd": str(tmp_path), "prompt": "x"}
        )
        assert not all_unset.is_error, all_unset.content
        unset_payload = _payload(all_unset.structured_content)
        unset_members = cast(list[dict[str, Any]], unset_payload["members"])
        assert len(unset_members) == 2
        assert {m["provider"] for m in unset_members} == {"claude", "codex"}
        await client.call_tool(
            "cancel", {"id": cast(dict[str, Any], unset_payload["round"])["round_id"]}
        )

        # One account may fill several seats with different pinned models. An unusable pinned model
        # moves on to the seat's fallback, a seat without one follows the App, and the model an
        # older file left beside the CLI is never used (ADR-0166).
        saved_members = (root / "members.json").read_text()
        members_doc = json.loads(saved_members)
        members_doc["clis"]["claude"] = {
            "models": {"opus": {"efforts": ["low", "high"]}, "sonnet": {}},
            "allowed_models": ["opus", "sonnet"],
        }
        members_doc["modes"]["discussion"]["claude"] = {"models": [], "default": "sonnet"}
        (root / "members.json").write_text(json.dumps(members_doc))
        saved_settings = (root / "settings.json").read_text()
        (root / "settings.json").write_text(json.dumps({"version": 1}))
        opus: dict[str, object] = {
            "provider": "claude",
            "pinned": {"model": "opus", "effort": "low"},
        }
        roles_doc["meeting_pinned"] = {
            "count": 4,
            "seats": [
                opus,
                {"provider": "claude", "pinned": {"model": "sonnet"}},
                {"provider": "claude", "pinned": {"model": "gone"}, "fallbacks": [opus]},
                {"provider": "claude", "model": "opus", "effort": "low"},
            ],
        }
        (root / "orchestration.json").write_text(json.dumps(roles_doc))
        pinned_listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert [
            seat["model"] for seat in cast(dict[str, Any], pinned_listed["meeting"])["seats"]
        ] == ["opus", "sonnet", "opus", "sonnet"]
        assert [
            seat.get("pinned") for seat in cast(dict[str, Any], pinned_listed["meeting"])["seats"]
        ] == [True, True, True, None]
        assert [
            fallback["pinned"]
            for fallback in cast(dict[str, Any], pinned_listed["meeting"])["seats"][2]["fallbacks"]
        ] == [True]
        pinned = await client.call_tool(
            "run_round", {"title": "Pinned", "cwd": str(tmp_path), "prompt": "x"}
        )
        assert not pinned.is_error, pinned.content
        pinned_payload = _payload(pinned.structured_content)
        pinned_members = cast(list[dict[str, Any]], pinned_payload["members"])
        assert [(m["id"], m["model"]) for m in pinned_members] == [
            ("claude", "opus"),
            ("claude-2", "sonnet"),
            ("claude-3", "opus"),
            ("claude-4", "sonnet"),
        ]
        assert pinned_members[0]["effort"] == pinned_members[2]["effort"] == "low"
        assert pinned_members[2]["seat_fallback"]["position"] == 1
        await client.call_tool(
            "cancel", {"id": cast(dict[str, Any], pinned_payload["round"])["round_id"]}
        )
        (root / "members.json").write_text(saved_members)
        (root / "settings.json").write_text(saved_settings)

        # No App meeting configured still refuses omitting members.
        roles_doc["meeting"] = roles_doc["meeting_pinned"] = None
        (root / "orchestration.json").write_text(json.dumps(roles_doc))
        refused = await client.call_tool(
            "run_round", {"title": "None", "cwd": str(tmp_path), "prompt": "x"}
        )
        assert refused.is_error and (
            "members was omitted but the App has no meeting seats for this host; pass members."
        ) in str(refused.content)
        (root / "orchestration.json").write_text(saved_roles)

        # Cooldown on claude@work shows up on list_members.meeting too:
        # seat 0 skips grok (uninstalled) and claude@work (cooldown) -> picks codex (pos 2);
        # seat 1 skips claude@work (cooldown) -> picks claude default (pos 1).
        provider_health.record(root, "claude", "quota", account="work")
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        meeting_listed = cast(dict[str, Any], listed["meeting"])
        meeting_seats = cast(list[dict[str, Any]], meeting_listed["seats"])
        assert meeting_seats[0]["provider"] == "codex"
        assert meeting_seats[0]["fallback_position"] == 2
        assert meeting_seats[1]["provider"] == "claude"
        assert "account" not in meeting_seats[1]
        assert meeting_seats[1]["fallback_position"] == 1

    # 3. With T3 orchestration enabled on a T3 host, t3_list_members exposes meeting status
    #    both for active presets and for t3_only (off outside T3, selected inside T3).
    (root / "t3-seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "enabled": True,
                "bosses": ["codex"],
                "seats": [
                    {
                        "id": "explorer-easy",
                        "kind": "explorer",
                        "role": "通用探索",
                        "description": "探索",
                        "access": "read",
                        "difficulty": "easy",
                        "candidates": [{"instance": "inst-1", "model": "gpt-6", "options": []}],
                    }
                ],
            }
        )
    )
    from agentnave import mcp_runtime, t3, t3_mcp, t3_seats

    def _t3_mode(*_args: object) -> str:
        return "main"

    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(t3, "current_t3_mode", _t3_mode)
    monkeypatch.setattr(t3_mcp, "current_t3_mode", _t3_mode)
    monkeypatch.setattr(t3_seats, "current_t3_mode", _t3_mode)
    monkeypatch.setenv("T3CODE_HOME", str(tmp_path / "t3-empty"))
    async with Client(mcp) as client:
        t3_listed = _payload((await client.call_tool("list_members", {})).structured_content)
        t3_meeting = cast(dict[str, Any], t3_listed["meeting"])
        t3_seats_out = cast(list[dict[str, Any]], t3_meeting["seats"])
        assert t3_meeting["count"] == 2
        assert t3_seats_out[0]["provider"] == "codex"
        assert "task" in cast(list[str], t3_listed["restricted"])

        # A user freeze is named here too, with how to lift it, and follows the CLI asked about.
        assert "frozen" not in t3_listed
        for cli in ("grok", "pi"):
            frozen = await client.call_tool(
                "set_provider_cooldown", {"provider": cli, "minutes": 60}
            )
            assert not frozen.is_error, frozen.content
        for args, clis in (({}, ["grok", "pi"]), ({"provider": "grok"}, ["grok"])):
            t3_listed = _payload((await client.call_tool("list_members", args)).structured_content)
            reasons = cast(list[str], t3_listed["frozen"])
            assert [reason.split()[0] for reason in reasons] == clis
            assert all("clear_provider_cooldown(" in reason for reason in reasons)
        for tool in ("set_provider_cooldown", "clear_provider_cooldown"):
            wildcard: dict[str, Any] = {"provider": "grok", "model": "*"}
            if tool == "set_provider_cooldown":
                wildcard["minutes"] = 60
            assert "omit model" in str((await client.call_tool(tool, wildcard)).content)
        for cli in ("grok", "pi"):
            cleared = await client.call_tool("clear_provider_cooldown", {"provider": cli})
            assert cleared.structured_content == {"cleared": True}

        # t3_only: orchestration.json preset="off", still exposes meeting for selected T3 host.
        orch_doc = json.loads((root / "orchestration.json").read_text())
        orch_doc["preset"] = "off"
        (root / "orchestration.json").write_text(json.dumps(orch_doc))
        t3_only_listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert "task" in cast(list[str], t3_only_listed["restricted"])
        assert cast(dict[str, Any], t3_only_listed["meeting"])["count"] == 2

    # 4. Fixed seats (no fallbacks / explicit model) before or after fallback seats reserve slots first:
    #    seat 'a' (with fallback) comes BEFORE fixed seat 'b' while claude limit=1 -> 'a' switches to codex.
    def _no_t3_mode(*_args: object) -> str:
        return "none"

    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(t3, "current_t3_mode", _no_t3_mode)
    monkeypatch.setattr(t3_mcp, "current_t3_mode", _no_t3_mode)
    monkeypatch.setattr(t3_seats, "current_t3_mode", _no_t3_mode)
    provider_health.clear(root, "claude", account="work")
    async with Client(mcp) as client:
        mixed = await client.call_tool(
            "run_round",
            {
                "title": "Fixed Before Fallback",
                "cwd": str(tmp_path),
                "members": [
                    {
                        "id": "a",
                        "provider": "claude",
                        "account": "work",
                        "fallbacks": [{"provider": "codex"}],
                    },
                    {"id": "b", "provider": "claude", "account": "work"},
                ],
                "seats": ["a", "b"],
                "prompt": "both run",
                "wait": True,
            },
        )
        assert not mixed.is_error, mixed.content
        mixed_payload = _payload(mixed.structured_content)
        assert cast(dict[str, Any], mixed_payload["wait"])["all_finished"] is True
        mixed_members = [
            cast(dict[str, Any], item) for item in cast(list[object], mixed_payload["members"])
        ]
        assert mixed_members[0]["provider"] == "codex"
        assert mixed_members[1]["provider"] == "claude"
        assert mixed_members[1].get("account") == "work"

        # 5. list_members.meeting honors full account concurrency slots, and run_round skips
        #    a cooling-down primary when no explicit model locks it.
        from agentnave import account_limits, seat_fallbacks

        orch_doc["preset"] = "decision"
        (root / "orchestration.json").write_text(json.dumps(orch_doc))
        claim = account_limits.acquire_slot("claude", "work")
        try:
            full_listed = _payload((await client.call_tool("list_members", {})).structured_content)
        finally:
            claim.release()
        full_seats = cast(
            list[dict[str, Any]], cast(dict[str, Any], full_listed["meeting"])["seats"]
        )
        assert full_seats[0]["provider"] == "codex"
        assert full_seats[0]["fallback_position"] == 2
        assert "concurrency limit" in str(full_seats[0]["fallbacks"][0]["reason"])
        assert full_seats[1]["provider"] == "claude" and "account" not in full_seats[1]
        assert full_seats[1]["fallback_position"] == 1

        provider_health.record(root, "codex", "quota")
        try:
            cooled = await client.call_tool(
                "run_round",
                {
                    "title": "Cooldown Fallback",
                    "cwd": str(tmp_path),
                    "members": [
                        {"id": "a", "provider": "codex", "fallbacks": [{"provider": "claude"}]},
                        {"id": "b", "provider": "claude", "account": "work"},
                    ],
                },
            )
            assert not cooled.is_error, cooled.content
            cooled_member = cast(
                dict[str, Any],
                cast(list[object], _payload(cooled.structured_content)["members"])[0],
            )
            assert cooled_member["provider"] == "claude"
            cooled_fb = cast(dict[str, Any], cooled_member["seat_fallback"])
            assert "cooling down" in str(cooled_fb["skipped"][0]["reason"])

            # All candidates unusable -> select_meeting_choice falls back to primary with no receipt.
            picked, opts, applied, receipt = seat_fallbacks.select_meeting_choice(
                seat_fallbacks.MeetingSeatChoice(provider="grok"),
                [seat_fallbacks.MeetingSeatChoice(provider="codex")],
                {},
                document=None,
                permissions=None,
                excluded=frozenset(),
                installed=lambda name: name != "grok",
                health=provider_health.active(root),
                remaining_slots={},
                limits={},
            )
            assert picked == seat_fallbacks.MeetingSeatChoice(provider="grok")
            assert opts == {} and applied == [] and receipt is None
        finally:
            provider_health.clear(root, "codex")


@pytest.mark.asyncio
async def test_review_slots_v2_dispatch_inheritance_aliases_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch)
    root = tmp_path / "data"
    root.mkdir(exist_ok=True)
    async with Client(mcp) as client:
        # 1. Unconfigured review-main -> distinct not_configured error; explicit provider+model works.
        unconfigured = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"seat": "review-main", "role": "主审", "prompt": "ok"}],
                "cwd": str(tmp_path),
            },
        )
        assert unconfigured.is_error and "not_configured" in str(unconfigured.content)
        skill_fallback = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            seat="review-main",
            role="主审",
            provider="claude",
            provider_options={"model": "skill-picked"},
        )
        assert skill_fallback["model"] == "skill-picked" and skill_fallback["access"] == "read"

        # 2. review-slots.json configures review-main; review-verify inherits it with fresh-thread note.
        (root / "review-slots.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "local": {
                        "review-main": {
                            "provider": "claude",
                            "model": "main-model",
                            "effort": "high",
                        }
                    },
                }
            )
        )
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        review_map = _payload(listed["review"])
        assert set(review_map) == {"review-main", "review-quick", "review-verify"}
        assert "configured" not in _payload(review_map["review-main"])
        assert _payload(review_map["review-main"]) == {"candidates": 1, "usable": 1}
        assert _payload(review_map["review-verify"])["inherited_from"] == "review-main"
        main_detail = _payload(
            _payload(
                (await client.call_tool("list_members", {"seat": "review-main"})).structured_content
            )["seat"]
        )
        assert cast(list[dict[str, object]], main_detail["candidates"])[0]["model"] == "main-model"

        verified = await _start_and_wait(
            client, cwd=str(tmp_path), seat="review-verify", role="独立验证"
        )
        assert verified["model"] == "main-model" and verified["access"] == "read"
        assert any(
            "fresh independent thread" in d for d in cast(list[str], verified["defaults_applied"])
        )
        assert "warnings" not in verified

        # 3. Decoupling: seat="review-main" + role="security-reviewer" treats role as label only.
        decoupled = await _start_and_wait(
            client, cwd=str(tmp_path), seat="review-main", role="security-reviewer"
        )
        assert decoupled["model"] == "main-model"
        assert "warnings" not in decoupled

        # 4. Legacy alias in seat="adversarial-verifier" maps to review-verify with warning.
        aliased = await _start_and_wait(
            client, cwd=str(tmp_path), seat="adversarial-verifier", role="反证"
        )
        assert aliased["model"] == "main-model"
        assert any("legacy alias" in d for d in cast(list[str], aliased["defaults_applied"]))
        assert any("Deprecated review role" in w for w in cast(list[str], aliased["warnings"]))

        # 5. Explicitly configured review-quick whose candidates are all cooling MUST NOT fall back to review-main.
        reset_time = datetime.now(UTC) + timedelta(minutes=20)

        def _which(cmd: str) -> str:
            return f"/usr/bin/{cmd}"

        monkeypatch.setattr("agentnave.adapters.base.shutil.which", _which)
        (root / "members.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "clis": {
                        "claude": {"models": {"main-model": {}, "quick-dead": {}}},
                        "pi": {"models": {"pi-fast": {}}},
                    },
                    "modes": {
                        "task": {
                            "claude": {
                                "models": ["main-model", "quick-dead"],
                                "default": "main-model",
                            },
                            "pi": {"models": ["pi-fast"], "default": "pi-fast"},
                        }
                    },
                }
            )
        )
        (root / "review-slots.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "local": {
                        "review-main": {"provider": "claude", "model": "main-model"},
                        "review-quick": {"provider": "claude", "model": "quick-dead"},
                    },
                }
            )
        )
        provider_health.record(root, "claude", "quota", "quick-dead", reset_time)
        try:
            blocked = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"seat": "review-quick", "role": "快审", "prompt": "ok"}],
                    "cwd": str(tmp_path),
                },
            )
            assert blocked.is_error
            msg = str(blocked.content)
            assert "quick-dead" in msg
            assert "no fallback to review-main" in msg
            assert "Earliest reset:" in msg
            assert "Suggested replacement:" in msg
        finally:
            provider_health.clear(root, "claude")


@pytest.mark.asyncio
async def test_codex_clean_account_dispatch_and_rollout_use_its_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.accounts import concurrency_bucket

    clean = tmp_path / "codex-clean"
    default = tmp_path / "codex-default"
    home = tmp_path / "home"
    for directory in (clean, default, home):
        directory.mkdir()
    root = tmp_path / "data"
    root.mkdir()
    (root / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "clean-codex",
                        "provider": "codex",
                        "label": "Clean",
                        "dir": str(clean),
                        "kind": "clean",
                        "managed": True,
                    },
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "Work",
                        "dir": str(home),
                        "managed": False,
                    },
                ],
            }
        )
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CODEX_HOME", str(default))
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    session_id = "01a14d5a-d23d-7263-b50d-ca6b5ac429dd"
    default_sid = "01a14d5a-d23d-7263-b50d-ca6b5ac429de"
    write_fake_cli(
        tmp_path,
        "codex",
        f"default_sid = {default_sid!r}\nclean_sid = {session_id!r}\n"
        + r"""
import json, os, pathlib, sys
from datetime import UTC, datetime

account_dir = pathlib.Path(os.environ["CODEX_HOME"])
sid = clean_sid if account_dir.name == "codex-clean" else default_sid

def send(**value):
    print(json.dumps(value), flush=True)

for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    if method == "initialize":
        send(id=request["id"], result={})
    elif method in ("thread/start", "thread/resume"):
        send(id=request["id"], result={"thread": {"id": sid}})
    elif method == "thread/archive":
        send(id=request["id"], result={})
    elif method == "turn/start":
        root = account_dir / "sessions/2026/01/01"
        root.mkdir(parents=True, exist_ok=True)
        with (root / f"rollout-test-{sid}.jsonl").open("a") as fp:
            fp.write(json.dumps({"type": "turn_context", "timestamp": datetime.now(UTC).isoformat(),
                                 "payload": {"model": "clean-model"}}) + "\n")
        send(id=request["id"], result={"turn": {"id": "turn"}})
        send(method="item/completed", params={"threadId": sid, "turnId": "turn",
             "item": {"type": "agentMessage", "id": "answer", "text": os.environ["HOME"]}})
        send(method="turn/completed", params={"threadId": sid,
             "turn": {"id": "turn", "status": "completed", "items": []}})
""",
    )
    task = {"role": "check", "provider": "codex", "prompt": "run"}
    args = {**task, "cwd": str(tmp_path)}
    async with Client(mcp) as client:
        for provider in ("codex", "antigravity"):
            refused = await client.call_tool(
                "start_agent", dispatch_args({**args, "provider": provider, "account": "work"})
            )
            assert refused.is_error and f"not registered for {provider}" in str(refused.content)
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert "accounts" not in listed
        codex_listed = _payload(
            (await client.call_tool("list_members", {"provider": "codex"})).structured_content
        )
        assert {
            "id": "clean-codex",
            "label": "Clean",
            "kind": "clean",
        } in cast(list[object], codex_listed["accounts"])
        started = await client.call_tool(
            "start_agent",
            {"cwd": str(tmp_path), "tasks": [{**task, "account": "clean-codex"}, task]},
        )
        assert not started.is_error, started.content
        receipt, default_receipt = cast(
            list[dict[str, object]], _payload(started.structured_content)["results"]
        )
        assert receipt["account"] == "clean-codex"
        assert receipt["supports_steer"] is True and default_receipt["supports_steer"] is True
        assert "account" not in default_receipt
        result = _first(await client.call_tool("wait", {"ids": [receipt["invocation_id"]]}))
        assert result["session_id"] == session_id
        assert result["output"] == str(home)
        history = await client.call_tool(
            "read_conversation", {"conversation_id": receipt["conversation_id"]}
        )
        (saved,) = cast(list[dict[str, object]], _payload(history.structured_content)["tasks"])
        assert saved["model"] == "clean-model"
        default_result = _first(
            await client.call_tool("wait", {"ids": [default_receipt["invocation_id"]]})
        )
        assert default_result["session_id"] == default_sid
        assert list(clean.glob(f"sessions/*/*/*/*-{session_id}.jsonl"))
        assert list(default.glob(f"sessions/*/*/*/*-{default_sid}.jsonl"))
        assert concurrency_bucket("codex", None) == concurrency_bucket("codex", "clean-codex")
        opened = await client.call_tool(
            "run_round",
            {
                "title": "Meeting",
                "cwd": str(tmp_path),
                "members": [
                    {"id": "one", "provider": "codex", "account": "clean-codex"},
                    {"id": "two", "provider": "codex"},
                ],
            },
        )
        assert not opened.is_error, opened.content
        members = cast(list[dict[str, object]], _payload(opened.structured_content)["members"])
        assert [m.get("account") for m in members] == ["clean-codex", None]
        monkeypatch.setenv("CODEX_HOME", str(clean))
        assert concurrency_bucket("codex", None) == concurrency_bucket("codex", "clean-codex")
        resumed = await client.call_tool(
            "start_agent", dispatch_args({**args, "session_id": session_id})
        )
        assert not resumed.is_error, resumed.content
        assert _payload(resumed.structured_content)["account"] == "clean-codex"


@pytest.mark.asyncio
async def test_dispatch_uses_prompt_title_and_collab_tools_use_native_chat_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    # Use an injected chat ID because dispatching to the current CLI may select a native seat.
    monkeypatch.setenv("AGENTNAVE_HOST_SESSION_ID", "collab-test")
    title = "查" * 24
    async with Client(mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "provider": "claude", "prompt": title + "查\ntake a nap"}
                ],
                "cwd": str(tmp_path),
            },
        )
        assert not started.is_error, started.content
        invocation = _payload(started.structured_content)["invocation_id"]
        queued = await client.call_tool(
            "send_to_agent",
            {"invocation_id": invocation, "mode": "cancel_queue"},
        )
        assert not queued.is_error, queued.content
        assert _payload(queued.structured_content)["delivery_status"] == "cancelled"
        history = _payload((await client.call_tool("list", {})).structured_content)
        (conversation,) = cast(list[dict[str, object]], history["conversations"])
        assert conversation["title"] == title
        await client.call_tool("cancel", {"id": invocation})


@pytest.mark.asyncio
async def test_specialist_fallback_group_and_native_dispatch_offload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0151 §1-2: specialist seats auto-fall back to same-difficulty general seat,
    disabled general seats never resurrect, unmappable native choices pre-filter to fallbacks,
    and mappable native_seat receipts carry structured native_dispatch."""
    _install_fake_claude(tmp_path, monkeypatch)
    from agentnave import provider_health

    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    provider_health.record(root, "grok", "quota", "missing-frontend")
    provider_health.record(root, "grok", "quota", "missing-frontend-mid")
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "enabled_roles": ["explorer", "worker"],
            "worker": {
                "easy": {"provider": "claude", "model": "general-easy"},
            },
            "custom_seats": [
                _own_seat("s-45ab", "grok", "write", difficulty="easy", model="missing-frontend"),
                _own_seat("s-9c47", "grok", "write", model="missing-frontend-mid"),
            ],
        },
    )
    async with Client(mcp) as client:
        # 1. Enabled specialist whose primary is uninstalled falls back to same-difficulty general seat.
        started = await _start_and_wait(client, cwd=str(tmp_path), seat="s-45ab", access="write")
        assert started["provider"] == "claude" and started["model"] == "general-easy"
        fb = cast(dict[str, Any], started["seat_fallback"])
        assert fb["fallback_seat"] == "worker-easy"
        assert fb["position"] == 1
        assert fb["skipped"][0]["provider"] == "grok"

        # 2. Never crosses difficulty tiers when worker-medium is absent.
        no_cross = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "mid", "seat": "s-9c47", "access": "write"}],
                "cwd": str(tmp_path),
            },
        )
        assert no_cross.is_error

        # 3. Disabling the general group removes the fallback.
        path = root / "seats.json"
        table = json.loads(path.read_text())
        table["enabled_roles"] = ["explorer"]
        path.write_text(json.dumps(table))
        disabled = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "doc", "seat": "s-45ab", "access": "write"}],
                "cwd": str(tmp_path),
            },
        )
        assert disabled.is_error and "general-easy" not in str(disabled.content)

    # 4. Unmappable native candidate (Claude pinned [1m]) pre-filters to fallback; mappable native
    #    seat emits structured native_dispatch.
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "host_cli": {"claude": "subagent"},
            "worker": {
                "easy": {
                    "provider": "claude",
                    "model": "claude-sonnet-4-5[1m]",
                    "effort": "medium",
                    "fallbacks": [
                        {"provider": "claude", "model": "claude-opus-5-5", "effort": "high"}
                    ],
                }
            },
        },
    )
    async with Client(mcp) as client:
        receipt = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "prompt": "hi", "seat": "worker-easy"}],
                        "cwd": str(tmp_path),
                    },
                )
            ).structured_content
        )
    assert receipt["status"] == "not_started" and receipt["reason"] == "native_seat"
    assert receipt["model"] == "claude-opus-5-5" and receipt["effort"] == "high"
    assert receipt["native_dispatch"] == {
        "tool": "Agent",
        "args": {"model": "opus", "effort": "high"},
    }
    assert cast(dict[str, Any], receipt["seat_fallback"])["position"] == 1

    # 4b. When a review slot with fallbacks has an unmappable native primary and every fallback
    #     is also unavailable, the error preserves the primary's specific unmappable reason.
    provider_health.record(root, "grok", "quota", "missing-fb")
    (root / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "local": {
                    "review-main": {
                        "provider": "claude",
                        "model": "claude-sonnet-4-5[1m]",
                        "effort": "medium",
                        "fallbacks": [{"provider": "grok", "model": "missing-fb"}],
                    }
                },
            }
        )
    )
    async with Client(mcp) as client:
        review_err = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "rev", "seat": "review-main"}],
                "cwd": str(tmp_path),
            },
        )
    review_err_text = str(review_err.content)
    assert review_err.is_error
    assert "only accepts family aliases and cannot pass 'claude-sonnet-4-5[1m]'" in review_err_text
    assert "claude/claude-sonnet-4-5[1m]: unavailable" not in review_err_text

    # 5. Published start_agent schema stays compact while server Pydantic still strictly validates.
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools}
        start_tool = tools["start_agent"]
        start_schema = start_tool.input_schema
        Draft202012Validator.check_schema(start_schema)
        task_props = _task_schema(start_schema)["properties"]
        assert "title" in task_props["role"]["description"]
        forward_description = task_props["forward"]["description"]
        assert len(forward_description.encode()) <= 150
        assert all(term in forward_description for term in ("wait", "message_id", "session_id"))
        assert "`forward`" in (start_tool.description or "")
        assert task_props["forward"] == {
            "type": "array",
            "description": forward_description,
            "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
        }
        assert task_props["isolation"] == {
            "type": "object",
            "properties": {"ref": {"type": "string"}},
        }
        assert "list_members(provider=...)" in str(
            task_props["provider_options"].get("description")
        )
        assert "costly fast only if asked" in str(task_props["provider_options"].get("description"))
        published_bytes = len(
            json.dumps(start_tool.model_dump(by_alias=True, exclude_none=True)).encode("utf-8")
        )
        assert published_bytes < 2600, published_bytes
        bad_forward = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "prompt": "hi",
                        "provider": "claude",
                        "forward": [{"message_id": "c:t:1", "view": "bogus"}],
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert bad_forward.is_error
        bad_iso = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "prompt": "hi",
                        "provider": "claude",
                        "isolation": {"bogus": "1"},
                    }
                ],
                "cwd": str(tmp_path),
            },
        )
        assert bad_iso.is_error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("picker", "access", "general"), [("boss", "read", "explorer"), ("decision", "write", "worker")]
)
async def test_shared_picker_custom_fallback_and_removed_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decision: _FakeDecisionClient,
    picker: str,
    access: str,
    general: str,
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    from agentnave import provider_health

    _install_fake_claude(tmp_path, monkeypatch, fixed_session=True)
    root.mkdir(exist_ok=True)
    provider_health.record(root, "claude", "quota", "model-rust")
    legacy_hint = access if picker == "boss" else ("write" if access == "read" else "read")
    custom = _own_seat("rust", "claude", legacy_hint, difficulty="easy")
    base = _own_seat(f"{general}-easy", "claude", access, kind=general, difficulty="easy")
    _write_own_seats(
        [custom, base], picker=picker, preset="decision" if picker == "boss" else "custom"
    )
    (root / "decision-seats.json").write_text("{broken")
    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools(cache_mode="refresh")).tools}
        assert ("recommend_seat" in tools) == (picker == "decision")
        seat_schema = _task_schema(tools["start_agent"].input_schema)["properties"]["seat"]
        assert seat_schema["type"] == "string" and "rust" not in str(seat_schema)
        if picker == "boss":
            assert "picker=boss" in seat_schema["description"]
        listed = _payload((await client.call_tool("list_members", {})).structured_content)
        assert _payload(listed["orchestration"])["picker"] == picker
        result = await _start_and_wait(
            client,
            cwd=str(tmp_path),
            seat="rust",
            **({"access": access} if picker == "decision" else {}),
        )
        assert result["access"] == access
        assert result["model"] == base["model"]
        assert _payload(result["seat_fallback"])["fallback_seat"] == base["id"]
        _write_own_seats([base], picker=picker)
        gone = await client.call_tool(
            "start_agent", dispatch_args({"session_id": "session-e2e", "prompt": "continue"})
        )
        assert (
            gone.is_error and "rust" in str(gone.content) and "does not exist" in str(gone.content)
        )

        def last_choice(count: int) -> int:
            return count - 1

        monkeypatch.setattr("agentnave.seat_fallbacks.draw_below", last_choice)
        base["fallbacks"] = [{"provider": "claude", "model": "second"}]
        _write_own_seats([base], picker=picker, random_candidates=True)
        drawn = await _start_and_wait(client, cwd=str(tmp_path), seat=base["id"])
        assert drawn["model"] == "second" and _payload(drawn["seat_fallback"])["random"]
        _write_own_seats([], picker=picker)
        for explicit in ({}, {"seat": base["id"]}):
            gone = await client.call_tool(
                "start_agent",
                dispatch_args({"session_id": "session-e2e", "prompt": "continue", **explicit}),
            )
            assert gone.is_error and f"{general}-easy" in str(gone.content)
            assert "does not exist" in str(gone.content)
        assert not decision.calls and not decision.batches


@pytest.mark.asyncio
async def test_start_agent_isolated_ref_review_keeps_commit_auto_releases_and_preserves_family(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    git = [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
    ]
    write_group_seats(
        root / "seats.json",
        {
            "picker": "boss",
            "custom_seats": [
                {
                    "id": "dev-medium",
                    "kind": "custom",
                    "difficulty": "medium",
                    "role": "开发",
                    "description": "实现",
                    "access": "write",
                    "provider": "claude",
                    "model": "claude-sonnet-4-6",
                }
            ],
        },
    )
    (root / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": "parallel"}), encoding="utf-8"
    )
    (root / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "local": {
                    "review-main": {
                        "provider": "claude",
                        "model": "claude-opus-4-6",
                        "fallbacks": [{"provider": "claude", "model": "gemini-2.5-pro"}],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    started_marker = tmp_path / "reviewer.started"
    proceed_marker = tmp_path / "reviewer.proceed"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, pathlib, subprocess, sys, time\n"
        "prompt = sys.stdin.read()\n"
        "cwd = pathlib.Path.cwd()\n"
        "git = ['git', '-c', 'commit.gpgsign=false', '-c', 'user.name=T', '-c', 'user.email=t@t']\n"
        "if 'WRITE_V1' in prompt:\n"
        "    (cwd / 'packages' / 'app' / 'index.py').write_text('x = 2\\n', encoding='utf-8')\n"
        "    subprocess.run([*git, 'add', 'packages/app/index.py'], check=True)\n"
        "    subprocess.run([*git, 'commit', '-q', '-m', 'v1'], check=True)\n"
        "    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
        "    out = json.dumps({'head': head})\n"
        "    print(json.dumps({'type': 'result', 'result': out, 'session_id': 'sess-w', 'num_turns': 1, 'is_error': False}))\n"
        "elif 'REVIEW_R1' in prompt:\n"
        f"    pathlib.Path({str(started_marker)!r}).write_text('ready', encoding='utf-8')\n"
        f"    deadline = time.monotonic() + 15.0\n"
        f"    while not pathlib.Path({str(proceed_marker)!r}).is_file():\n"
        "        if time.monotonic() > deadline:\n"
        "            raise RuntimeError('timed out waiting for proceed marker')\n"
        "        time.sleep(0.02)\n"
        "    (cwd / 'cache.ignored').write_text('temp', encoding='utf-8')\n"
        "    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
        "    content = (cwd / 'packages' / 'app' / 'index.py').read_text(encoding='utf-8').strip()\n"
        "    out = json.dumps({'head': head, 'content': content})\n"
        "    print(json.dumps({'type': 'result', 'result': out, 'session_id': 'sess-r1', 'num_turns': 1, 'is_error': False}))\n"
        "elif 'REVIEW_RESUME' in prompt:\n"
        "    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
        "    content = (cwd / 'packages' / 'app' / 'index.py').read_text(encoding='utf-8').strip()\n"
        "    log_all = subprocess.check_output(['git', 'log', '--all', '--oneline'], text=True)\n"
        "    out = json.dumps({'head': head, 'content': content, 'sees_v2': 'v2' in log_all})\n"
        "    print(json.dumps({'type': 'result', 'result': out, 'session_id': 'sess-r1', 'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    async with Client(mcp) as client:
        writer = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "seat": "dev-medium",
                                "access": "write",
                                "isolation": {},
                                "prompt": "WRITE_V1",
                            }
                        ],
                        "cwd": str(repo),
                        "wait": True,
                        "manager_session_id": "boss-iso-review",
                    },
                )
            ).structured_content
        )
        wt_lead = Path(str(_payload(writer["isolation"])["path"]))
        writer_update = cast(list[dict[str, Any]], _payload(writer["wait"])["updates"])[0]
        commit_v1 = json.loads(str(writer_update["output"]))["head"]

        review_start = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "seat": "review-main",
                                "access": "read",
                                "isolation": {"ref": commit_v1},
                                "prompt": "REVIEW_R1",
                            }
                        ],
                        "cwd": str(wt_lead),
                        "wait": False,
                        "manager_session_id": "boss-iso-review",
                    },
                )
            ).structured_content
        )
        wt_rev = Path(str(_payload(review_start["isolation"])["path"]))
        assert wt_rev != wt_lead
        assert _payload(review_start["isolation"])["base_oid"] == commit_v1
        assert review_start["model"] == "gemini-2.5-pro"
        family = _payload(review_start["review_family"])
        assert family["relation"] == "different"
        assert family["implementers"] == [
            {"model": "claude-sonnet-4-6", "source": "task", "family": "Claude"}
        ]

        deadline = time.monotonic() + 15.0
        while not started_marker.is_file():
            assert time.monotonic() < deadline, "reviewer did not start in time"
            await asyncio.sleep(0.02)

        (wt_lead / "packages" / "app" / "index.py").write_text("x = 3\n", encoding="utf-8")
        subprocess.run(
            [*git, "add", "packages/app/index.py"], cwd=wt_lead, check=True, capture_output=True
        )
        subprocess.run([*git, "commit", "-m", "v2"], cwd=wt_lead, check=True, capture_output=True)
        commit_v2 = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=wt_lead, check=True, capture_output=True, text=True
        ).stdout.strip()
        assert commit_v2 != commit_v1
        proceed_marker.write_text("go", encoding="utf-8")

        waited = _payload(
            (
                await client.call_tool(
                    "wait",
                    {
                        "ids": [review_start["invocation_id"]],
                        "gather": True,
                        "manager_session_id": "boss-iso-review",
                    },
                )
            ).structured_content
        )
        rev_update = cast(list[dict[str, Any]], waited["updates"])[0]
        rev_body = json.loads(str(rev_update["output"]))
        assert rev_body == {"head": commit_v1, "content": "x = 2"}
        assert not wt_rev.exists()
        listed = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {"action": "list", "manager_session_id": "boss-iso-review"},
                )
            ).structured_content
        )
        assert [item["id"] for item in cast(list[dict[str, Any]], listed["items"])] == [
            wt_lead.name
        ]

        resumed = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "session_id": rev_update["session_id"],
                                "access": "read",
                                "prompt": "REVIEW_RESUME",
                            }
                        ],
                        "wait": True,
                        "manager_session_id": "boss-iso-review",
                    },
                )
            ).structured_content
        )
        resumed_update = cast(list[dict[str, Any]], _payload(resumed["wait"])["updates"])[0]
        resumed_body = json.loads(str(resumed_update["output"]))
        assert resumed_body == {"head": commit_v1, "content": "x = 2", "sees_v2": True}
        assert not wt_rev.exists()


@pytest.mark.asyncio
async def test_start_agent_isolated_resume_cwd_correction_and_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_claude(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    subdir = repo / "packages" / "app"
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()

    async with Client(mcp) as client:
        # Start two isolated threads: one in subdir (kept), one in repo root (another worktree).
        first = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "iso-sub",
                                "provider": "claude",
                                "prompt": "work",
                                "access": "write",
                                "isolation": {},
                            }
                        ],
                        "cwd": str(subdir),
                        "manager_session_id": "iso-cwd-chat",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        first_iso = _payload(first["isolation"])
        wt_id = str(first_iso["id"])
        wt_cwd = str(first_iso["cwd"])
        first_sid = str(
            cast(list[dict[str, Any]], _payload(first["wait"])["updates"])[0]["session_id"]
        )

        other = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "iso-other",
                                "provider": "claude",
                                "prompt": "other",
                                "access": "write",
                                "isolation": {},
                            }
                        ],
                        "cwd": str(repo),
                        "manager_session_id": "iso-cwd-other",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        other_wt = str(_payload(other["isolation"])["path"])

        # 1. Omitting per-item cwd (with top-level cwd set to main repo or unrelated) keeps wt_cwd.
        top_only = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"prompt": "keep", "session_id": first_sid, "access": "write"}],
                        "cwd": str(unrelated),
                        "manager_session_id": "iso-cwd-chat",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        assert _payload(top_only["isolation"])["cwd"] == wt_cwd
        assert "defaults_applied" not in top_only

        # 2. Explicit per-item cwd matching main root or corresponding subdir is corrected back.
        for passed in (str(repo), str(subdir)):
            corrected = _payload(
                (
                    await client.call_tool(
                        "start_agent",
                        {
                            "tasks": [
                                {
                                    "prompt": "fix",
                                    "session_id": first_sid,
                                    "cwd": passed,
                                    "access": "write",
                                }
                            ],
                            "manager_session_id": "iso-cwd-chat",
                            "wait": True,
                        },
                    )
                ).structured_content
            )
            assert _payload(corrected["isolation"])["cwd"] == wt_cwd
            assert corrected["defaults_applied"] == [f"cwd (kept isolated worktree {wt_id})"]

        # 3. Explicit per-item cwd pointing to unrelated dir or another worktree is refused.
        for wrong in (str(unrelated), other_wt):
            rejected = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "prompt": "wrong",
                            "session_id": first_sid,
                            "cwd": wrong,
                            "access": "write",
                        }
                    ],
                    "manager_session_id": "iso-cwd-chat",
                },
            )
            assert rejected.is_error
            text = "\n".join(
                item.text for item in rejected.content if isinstance(item, TextContent)
            )
            assert repr(wt_cwd) in text and repr(wrong) in text and "omit cwd" in text

        # 3b. Symlinked historical subdir pointing to main repo cannot bypass correction (V2).
        if sys.platform != "win32":
            wt_sub_path = Path(wt_cwd)
            saved_sub = tmp_path / "saved-sub"
            wt_sub_path.rename(saved_sub)
            wt_sub_path.symlink_to(repo)
            symlink_escape = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "prompt": "symlink-escape",
                            "session_id": first_sid,
                            "cwd": str(repo),
                            "access": "write",
                        }
                    ],
                    "manager_session_id": "iso-cwd-chat",
                },
            )
            assert symlink_escape.is_error and "replaced by a link" in str(symlink_escape.content)
            wt_sub_path.unlink()
            saved_sub.rename(wt_sub_path)

        # 4. After explicit release, resuming with main repo cwd is refused (never runs in main).
        released = _payload(
            (
                await client.call_tool(
                    "isolated_dirs",
                    {
                        "action": "release",
                        "id": wt_id,
                        "manager_session_id": "iso-cwd-chat",
                    },
                )
            ).structured_content
        )
        assert released["status"] == "deleted"
        after_release = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "prompt": "after-release",
                        "session_id": first_sid,
                        "cwd": str(repo),
                        "access": "write",
                    }
                ],
                "manager_session_id": "iso-cwd-chat",
            },
        )
        assert after_release.is_error and wt_id in str(after_release.content)

        # 5. Symlink loop in batch preflight or resume path is rejected cleanly without RuntimeError (V4).
        if sys.platform != "win32":
            loop_a = tmp_path / "loop-a"
            loop_b = tmp_path / "loop-b"
            loop_a.symlink_to(loop_b)
            loop_b.symlink_to(loop_a)
            batch_loop_res = await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "role": "good-sibling",
                            "provider": "claude",
                            "prompt": "ok",
                            "cwd": str(unrelated),
                            "access": "read",
                        },
                        {
                            "prompt": "loop-item",
                            "session_id": first_sid,
                            "cwd": str(loop_a),
                            "access": "write",
                        },
                    ],
                    "manager_session_id": "iso-cwd-chat",
                },
            )
            if batch_loop_res.is_error:
                # Python 3.12 rejects the symlink loop cleanly at batch preflight (zero starts).
                assert "cwd cannot be resolved" in str(batch_loop_res.content)
            else:
                loop_results = cast(
                    list[dict[str, Any]], _payload(batch_loop_res.structured_content)["results"]
                )
                assert loop_results[0]["status"] == "running"
                assert loop_results[1]["status"] == "not_started"
                await client.call_tool(
                    "wait",
                    {
                        "ids": [loop_results[0]["invocation_id"]],
                        "gather": True,
                        "manager_session_id": "iso-cwd-chat",
                    },
                )


@pytest.mark.asyncio
async def test_start_agent_batch_mixes_new_and_resumed_sessions_and_blocks_double_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: _FakeDecisionClient
) -> None:
    script = tmp_path / ("claude.py" if os.name == "nt" else "claude")
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "prompt = sys.stdin.buffer.read().decode()\n"
        f"prompt = prompt.split({TASK_SEPARATOR!r}, 1)[0].strip()\n"
        "resumed = next((a.split('=', 1)[1] for a in sys.argv if a.startswith('--resume=')), None)\n"
        "sid = resumed or f'sess-{prompt}'\n"
        "print(json.dumps({'type':'result','result':'ok','session_id':sid,'num_turns':1,'is_error':False}))\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    if os.name == "nt":
        (tmp_path / "claude.cmd").write_text(
            f'@"{sys.executable}" -X utf8 "%~dp0claude.py" %*\n', encoding="utf-8"
        )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    _write_own_seats([_own_seat("a", "claude", "write"), _own_seat("b", "claude", "read")])
    _write_decision_key()
    (Path(os.environ["AGENTNAVE_DATA_DIR"]) / "settings.json").write_text(
        json.dumps({"version": 1, "max_running": 4})
    )
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    other_dir = tmp_path / "other"
    other_dir.mkdir()

    async with Client(mcp) as client:
        # Prepare a plain thread in repo and an isolated thread in repo.
        plain = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "plain-writer",
                                "prompt": "plain-init",
                                "seat": "a",
                                "access": "write",
                            }
                        ],
                        "cwd": str(repo),
                        "manager_session_id": "batch-mix",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        plain_inv = str(plain["invocation_id"])
        plain_sid = str(
            cast(list[dict[str, Any]], _payload(plain["wait"])["updates"])[0]["session_id"]
        )

        isolated = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "iso-writer",
                                "prompt": "iso-init",
                                "seat": "a",
                                "access": "write",
                                "isolation": {},
                            }
                        ],
                        "cwd": str(repo),
                        "manager_session_id": "batch-mix",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        iso_wt_cwd = str(_payload(isolated["isolation"])["cwd"])
        iso_sid = str(
            cast(list[dict[str, Any]], _payload(isolated["wait"])["updates"])[0]["session_id"]
        )

        # AGN invocation handle passed as session_id in a batch is rejected upfront (zero starts).
        handle_err = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "new-one", "prompt": "ok", "access": "read", "cwd": str(other_dir)},
                    {"prompt": "bad", "session_id": plain_inv},
                ],
                "manager_session_id": "batch-mix",
            },
        )
        assert handle_err.is_error and "AgentNave handle" in str(handle_err.content)
        assert decision.batches == []

        # Batch mixing a new auto-picked task + isolated resume (omitting cwd/seat/provider,
        # and explicit conversation_id=None) sends only the new task to recommend_many.
        decision.answers = [ChoiceAnswer("custom:role a")]
        mixed = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "new-writer",
                                "prompt": "ok",
                                "access": "write",
                                "conversation_id": None,
                            },
                            {
                                "prompt": "resume-iso",
                                "session_id": iso_sid,
                                "access": "write",
                            },
                        ],
                        "cwd": str(repo),
                        "manager_session_id": "batch-mix",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        assert len(decision.batches) == 1 and len(decision.batches[0]) == 1
        results = cast(list[dict[str, Any]], mixed["results"])
        assert all(item["status"] == "running" for item in results), results
        assert _payload(results[1]["isolation"])["cwd"] == iso_wt_cwd

        # Same-checkout write conflict: new writer owns repo, resumed plain writer in repo is refused.
        conflict = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "main-writer",
                                "prompt": "ok",
                                "seat": "a",
                                "access": "write",
                            },
                            {
                                "prompt": "resume-conflict",
                                "session_id": plain_sid,
                                "access": "write",
                            },
                        ],
                        "cwd": str(repo),
                        "manager_session_id": "batch-mix",
                    },
                )
            ).structured_content
        )
        conflict_results = cast(list[dict[str, Any]], conflict["results"])
        assert conflict_results[0]["status"] == "running"
        assert conflict_results[1]["status"] == "not_started"
        assert "Another write task already owns this checkout" in str(
            _payload(conflict_results[1]["error"])["message"]
        )
        await client.call_tool(
            "wait",
            {
                "ids": [conflict_results[0]["invocation_id"]],
                "gather": True,
                "manager_session_id": "batch-mix",
            },
        )

        # Same-checkout write conflict also blocks a resumed thread that omits access (V1).
        unseated = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "unseated-writer",
                                "provider": "claude",
                                "prompt": "unseated-init",
                            }
                        ],
                        "cwd": str(repo),
                        "manager_session_id": "batch-mix",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        unseated_sid = str(
            cast(list[dict[str, Any]], _payload(unseated["wait"])["updates"])[0]["session_id"]
        )
        omitted_access_conflict = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "main-writer-2",
                                "prompt": "ok",
                                "seat": "a",
                                "access": "write",
                            },
                            {
                                "prompt": "resume-no-access",
                                "session_id": unseated_sid,
                            },
                        ],
                        "cwd": str(repo),
                        "manager_session_id": "batch-mix",
                    },
                )
            ).structured_content
        )
        omitted_results = cast(list[dict[str, Any]], omitted_access_conflict["results"])
        assert omitted_results[0]["status"] == "running"
        assert omitted_results[1]["status"] == "not_started"
        assert "Another write task already owns this checkout" in str(
            _payload(omitted_results[1]["error"])["message"]
        )
        await client.call_tool(
            "wait",
            {
                "ids": [omitted_results[0]["invocation_id"]],
                "gather": True,
                "manager_session_id": "batch-mix",
            },
        )

        # An undeclared-access new task does not trigger auto-isolation for a later new write task
        # in a non-git directory (matches sequential calls).
        non_git_batch = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {"role": "undeclared-new", "provider": "claude", "prompt": "ok"},
                            {
                                "role": "declared-write",
                                "provider": "claude",
                                "prompt": "ok",
                                "access": "write",
                            },
                        ],
                        "cwd": str(other_dir),
                        "manager_session_id": "batch-mix",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        non_git_results = cast(list[dict[str, Any]], non_git_batch["results"])
        assert all(item["status"] == "running" for item in non_git_results)
        assert all("isolation" not in item for item in non_git_results)
