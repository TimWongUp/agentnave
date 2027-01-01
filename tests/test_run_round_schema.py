from __future__ import annotations

import inspect
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from jsonschema import Draft202012Validator
from mcp import Client

from agentnave import mcp_rounds, mcp_runtime, provider_health
from agentnave.host import Host
from agentnave.mcp_runtime import GroupSeatSpec
from agentnave.mcp_server import mcp


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("AGENTNAVE_HOST", raising=False)
    monkeypatch.delenv("AGENTNAVE_EXCLUDED_PROVIDERS", raising=False)
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / ("claude.py" if os.name == "nt" else "claude")
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys, uuid\n"
        "sys.stdin.buffer.read()\n"
        "print(json.dumps({'type': 'result', 'result': 'ok', 'session_id': uuid.uuid4().hex,\n"
        "                  'num_turns': 1, 'is_error': False}))\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    if os.name == "nt":
        (bin_dir / "claude.cmd").write_text(
            f'@"{sys.executable}" -X utf8 "%~dp0claude.py" %*\n', encoding="utf-8"
        )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return root


def _dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value)


def _no_host_session(_host: Host) -> None:
    return None


@pytest.mark.asyncio
async def test_run_round_published_schema_is_compact_and_valid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mcp_runtime, "host_session_id", _no_host_session)
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools}
    tool = tools["run_round"]
    desc = tool.description or ""
    schema = tool.input_schema

    Draft202012Validator.check_schema(schema)
    assert schema["additionalProperties"] is False
    assert schema.get("required") == ["manager_session_id"]

    published_bytes = len(
        json.dumps(
            {"description": desc, "inputSchema": schema},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    assert published_bytes <= 3200, published_bytes

    props = _dict(schema["properties"])
    expected_fields = {
        name for name in inspect.signature(mcp_rounds.run_round).parameters if name != "ctx"
    }
    assert set(props) == expected_fields

    # Core seats semantics stay visible in both tool description and seats parameter description.
    assert "remark" in desc and "App seats" in desc and "requires members" in desc
    seats_desc = str(_dict(props["seats"]).get("description", ""))
    assert "omitted" in seats_desc and "[]" in seats_desc and "remark" in seats_desc
    assert "App seats" in seats_desc and "requires members" in seats_desc

    # order retains its default value hint; key guardrails remain visible on other parameters.
    assert "parallel (default)" in str(_dict(props["order"]).get("description", ""))
    assert "decide_answers" in str(_dict(props["review"]).get("description", ""))
    assert "restrict tools in prompt" in str(_dict(props["isolated"]).get("description", ""))
    assert "group_id only" in str(_dict(props["retry_seats"]).get("description", ""))

    # forward is compacted like start_agent while keeping slice keys discoverable.
    forward = _dict(props["forward"])
    forward_desc = str(forward.get("description", ""))
    assert all(
        key in forward_desc for key in ("message_id", "view", "sections", "line_range", "max_chars")
    )
    assert forward == {
        "type": "array",
        "description": forward_desc,
        "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
    }

    # members keeps structural hints, single provider enum, and non-sandbox access warning.
    members = _dict(props["members"])
    assert "minItems" not in members and "maxItems" not in members
    member_items = _dict(members["items"])
    assert "additionalProperties" not in member_items
    assert member_items["required"] == ["id", "provider"]
    member_props = _dict(member_items["properties"])
    assert set(member_props) == set(GroupSeatSpec.model_fields)
    assert "pattern" not in _dict(member_props["id"])
    assert "enum" in _dict(member_props["provider"])
    assert "no OS sandbox" in str(_dict(member_props["access"]).get("description", ""))
    fallbacks = _dict(member_props["fallbacks"])
    assert fallbacks["items"] == {"type": "object"}
    assert "maxItems" not in fallbacks

    # Redundant facets are stripped from top-level fields.
    prompt_prop = _dict(props["prompt"])
    assert "minLength" not in prompt_prop and "maxLength" not in prompt_prop
    assert "default" not in _dict(props["order"])
    assert "default" not in _dict(props["review"])
    assert "default" not in _dict(props["wait"])


@pytest.mark.asyncio
async def test_run_round_runtime_pydantic_validation_remains_strict(tmp_path: Path) -> None:
    valid_members = [
        {"id": "a", "provider": "claude"},
        {"id": "b", "provider": "claude"},
    ]
    base_args = {
        "title": "Strict Validation",
        "cwd": str(tmp_path),
        "manager_session_id": "boss-1",
    }

    invalid_cases: list[tuple[str, dict[str, object]]] = [
        (
            "bad forward view",
            {
                **base_args,
                "members": valid_members,
                "prompt": "hi",
                "seats": ["a"],
                "forward": [{"message_id": "c:t:1", "view": "bogus"}],
            },
        ),
        (
            "bad forward extra field",
            {
                **base_args,
                "members": valid_members,
                "prompt": "hi",
                "seats": ["a"],
                "forward": [{"message_id": "c:t:1", "extra_field": 1}],
            },
        ),
        (
            "bad member provider",
            {
                **base_args,
                "members": [
                    {"id": "a", "provider": "nonexistent"},
                    {"id": "b", "provider": "claude"},
                ],
            },
        ),
        (
            "bad member id pattern",
            {
                **base_args,
                "members": [
                    {"id": "INVALID ID!", "provider": "claude"},
                    {"id": "b", "provider": "claude"},
                ],
            },
        ),
        (
            "bad member extra field",
            {
                **base_args,
                "members": [
                    {"id": "a", "provider": "claude", "unknown_field": True},
                    {"id": "b", "provider": "claude"},
                ],
            },
        ),
        (
            "too few members",
            {
                **base_args,
                "members": [{"id": "a", "provider": "claude"}],
            },
        ),
        (
            "bad fallback provider",
            {
                **base_args,
                "members": [
                    {
                        "id": "a",
                        "provider": "claude",
                        "fallbacks": [{"provider": "not-a-provider"}],
                    },
                    {"id": "b", "provider": "claude"},
                ],
            },
        ),
        (
            "too many fallbacks",
            {
                **base_args,
                "members": [
                    {
                        "id": "a",
                        "provider": "claude",
                        "fallbacks": [
                            {"provider": "codex"},
                            {"provider": "deepseek"},
                            {"provider": "grok"},
                            {"provider": "pi"},
                        ],
                    },
                    {"id": "b", "provider": "claude"},
                ],
            },
        ),
        (
            "bad provider_options value type",
            {
                **base_args,
                "members": [
                    {"id": "a", "provider": "claude", "provider_options": {"nested": {"x": 1}}},
                    {"id": "b", "provider": "claude"},
                ],
            },
        ),
        (
            "prompt exceeds max_length",
            {
                **base_args,
                "members": valid_members,
                "prompt": "x" * 12001,
            },
        ),
        (
            "empty prompt",
            {
                **base_args,
                "members": valid_members,
                "prompt": "",
            },
        ),
    ]

    async with Client(mcp) as client:
        for label, arguments in invalid_cases:
            res = await client.call_tool("run_round", arguments)
            assert res.is_error, f"Expected Pydantic rejection for {label}, got {res}"


@pytest.mark.asyncio
async def test_run_round_seats_omitted_and_empty_semantics(
    tmp_path: Path, isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_runtime, "HOST", Host(name="codex"))
    members = [
        {"id": "a", "provider": "claude"},
        {"id": "b", "provider": "claude"},
    ]
    async with Client(mcp) as client:
        # 1. New meeting with explicit members + prompt + omitted seats -> public remark, no round.
        created = await client.call_tool(
            "run_round",
            {
                "title": "Remark Semantics",
                "cwd": str(tmp_path),
                "members": members,
                "prompt": "Opening remark",
                "manager_session_id": "boss-1",
            },
        )
        assert not created.is_error, created.content
        created_data = _dict(created.structured_content)
        assert "round" not in created_data
        entries = cast(list[dict[str, object]], created_data["entries"])
        assert len(entries) == 1 and entries[0]["kind"] == "host"
        group_id = str(created_data["group_id"])

        # 2. Existing meeting + prompt + omitted seats -> public remark, no round.
        remark_omitted = await client.call_tool(
            "run_round",
            {
                "group_id": group_id,
                "prompt": "Follow-up remark (omitted seats)",
                "manager_session_id": "boss-1",
            },
        )
        assert not remark_omitted.is_error, remark_omitted.content
        assert "round" not in _dict(remark_omitted.structured_content)

        # 3. Existing meeting + prompt + seats=[] -> public remark, no round.
        remark_empty = await client.call_tool(
            "run_round",
            {
                "group_id": group_id,
                "prompt": "Follow-up remark (empty seats)",
                "seats": [],
                "manager_session_id": "boss-1",
            },
        )
        assert not remark_empty.is_error, remark_empty.content
        assert "round" not in _dict(remark_empty.structured_content)

        unconfigured = await client.call_tool(
            "run_round", {"title": "Missing App seats", "cwd": str(tmp_path)}
        )
        assert unconfigured.is_error and "no meeting seats" in str(unconfigured.content)

        # 4. New meeting with prompt + omitted members + omitted seats -> runs all App seats.
        isolated_env.mkdir(parents=True, exist_ok=True)
        (isolated_env / "orchestration.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "apps": {"codex": "meetings"},
                    "meeting": {
                        "count": 2,
                        "seats": [{"provider": "claude"}, {"provider": "claude"}],
                    },
                }
            ),
            encoding="utf-8",
        )
        empty = await client.call_tool(
            "run_round",
            {"title": "App seats only", "cwd": str(tmp_path), "manager_session_id": "boss-1"},
        )
        assert not empty.is_error, empty.content
        opened = _dict(empty.structured_content)
        assert opened["group_id"] and "round" not in opened and "entries" not in opened
        assert [m["id"] for m in cast(list[dict[str, object]], opened["members"])] == [
            "claude",
            "claude-2",
        ]

        app_meeting = await client.call_tool(
            "run_round",
            {
                "title": "App Meeting Default",
                "cwd": str(tmp_path),
                "prompt": "Discuss this",
                "manager_session_id": "boss-1",
            },
        )
        assert not app_meeting.is_error, app_meeting.content
        app_data = _dict(app_meeting.structured_content)
        app_members = cast(list[dict[str, object]], app_data["members"])
        assert [m["id"] for m in app_members] == ["claude", "claude-2"]
        round_data = _dict(app_data["round"])
        round_seats = cast(list[dict[str, object]], round_data["seats"])
        assert [seat["seat_id"] for seat in round_seats] == ["claude", "claude-2"]

        # 5. New meeting with prompt + omitted members + explicit seats=[] -> rejected.
        explicit_empty = await client.call_tool(
            "run_round",
            {
                "title": "App Meeting Explicit Empty",
                "cwd": str(tmp_path),
                "prompt": "Discuss this",
                "seats": [],
                "manager_session_id": "boss-1",
            },
        )
        assert explicit_empty.is_error and "needs title and members" in str(explicit_empty.content)

        # Wait briefly so background fake CLI tasks finish cleanly before teardown.
        await client.call_tool(
            "wait",
            {"ids": [str(round_data["round_id"])], "wait_seconds": 270},
        )


@pytest.mark.asyncio
async def test_saved_meeting_reports_only_requested_healthy_seats(
    tmp_path: Path, isolated_env: Path
) -> None:
    async with Client(mcp) as client:
        opened = await client.call_tool(
            "run_round",
            {
                "title": "Health",
                "cwd": str(tmp_path),
                "members": [
                    {"id": seat, "provider": "claude", "provider_options": {"model": seat}}
                    for seat in ("one", "two", "three", "unused")
                ],
            },
        )
        assert not opened.is_error, opened.content
        group = _dict(opened.structured_content)["group_id"]
        args = {"group_id": group, "seats": ["three", "one", "two"], "prompt": "Discuss"}
        provider_health.freeze(
            isolated_env, "claude", datetime.now(UTC) + timedelta(hours=1), "one"
        )
        partial = await client.call_tool("run_round", args)
        assert partial.is_error
        message = str(partial.content)
        assert f"group_id={group}" in message and "seat_id=one" in message
        assert "account=default" in message and "frozen by the user" in message
        assert "in App" in message and "clear_provider_cooldown" in message
        assert 'seats=["three", "two"]' in message and "unused" not in message
        provider_health.record(isolated_env, "claude", "auth")
        refused = await client.call_tool("run_round", args)
        assert refused.is_error
        message = str(refused.content)
        assert all(f"seat_id={seat}" in message for seat in ("one", "two", "three"))
        assert "cooling down after auth" in message and "Cannot continue" in message
        assert "in App" in message and "clear_provider_cooldown" in message
        assert "unused" not in message and "seats=[" not in message
