"""MCP Tasks: `wait` as a lazily collected background task on 2026-07-28 (ADR-0131)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest
from dispatch_args import dispatch_args
from fake_cli import write_fake_cli
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from mcp import Client
from mcp.client.extension import ClaimContext, ClientExtension, ResultClaim
from mcp.server import MCPServer
from mcp.shared.exceptions import MCPError
from mcp_startup import client_after_startup
from mcp_types import CallToolResult, Request, RequestParams, Result, TextContent
from pydantic import ConfigDict, TypeAdapter

from agentnave import mcp_runtime, mcp_wait_tasks, t3, wait_task_status
from agentnave.adapters.base import AdapterHooks
from agentnave.core import TASK_SEPARATOR
from agentnave.host import Host
from agentnave.mcp_payloads import FollowUpPayload, InvocationErrorPayload, WaitPayload
from agentnave.mcp_projection import compact_json, without_empty_fields
from agentnave.mcp_server import mcp
from agentnave.native_prompts import NativePrompt
from agentnave.transport import wait_delivery
from agentnave.transport.wait_delivery import DEFAULT_WAIT_DELIVERY, budget_wait
from agentnave.wait_guidance import (
    CODEX_TASK_WAIT_AGAIN,
    CODEX_TASK_WAIT_AGAIN_SHORT,
    CODEX_TASK_WAIT_NEXT,
    GATHER_NOTE,
    GATHER_NOTE_SHORT,
    TASK_ALREADY_WAITING,
    TASK_FOREGROUND_WAIT_AGAIN_SHORT,
    TASK_FOREGROUND_WAIT_NEXT,
    TASK_WAIT_AGAIN,
    TASK_WAIT_AGAIN_SHORT,
    TASK_WAIT_NEXT,
)
from agentnave.wait_task_status import WaitScan, detect_language, status_message

EXTENSION = "io.modelcontextprotocol/tasks"


def _installed(_adapter: AdapterHooks) -> bool:
    return True


@pytest.fixture(autouse=True)
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A Claude CLI that answers at once, or once the file named after WAIT: exists."""
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    wait_task_status.ui_language.cache_clear()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(
        bin_dir,
        "claude",
        "import json, os, sys, time\n"
        f"prompt = sys.stdin.read().split({TASK_SEPARATOR!r}, 1)[0].strip()\n"
        "if prompt.startswith('WAIT:'):\n"
        "    while not os.path.exists(prompt[5:]):\n"
        "        time.sleep(0.05)\n"
        "    with open(prompt[5:], encoding='utf-8') as flag:\n"
        "        contents = flag.read()\n"
        "    failed = contents == 'FAIL'\n"
        "    if contents.startswith('RESULT:'):\n"
        "        output = contents[7:]\n"
        "    else:\n"
        "        output = 'boom' if failed else 'ok'\n"
        "    session = 'sess-' + os.path.basename(prompt[5:])\n"
        "else:\n"
        "    output = 'ok'\n"
        "    session = 'sess-1'\n"
        "    failed = False\n"
        "print(json.dumps({'type': 'result', 'result': output, 'session_id': session, "
        "'num_turns': 1, 'is_error': failed}))\n"
        "sys.exit(1 if failed else 0)\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    yield bin_dir
    wait_task_status.ui_language.cache_clear()


@pytest.fixture
def runtimes(monkeypatch: pytest.MonkeyPatch) -> list[mcp_runtime.Runtime]:
    """The Runtime each in-process client's lifespan creates."""
    created: list[mcp_runtime.Runtime] = []
    original = mcp_runtime.Runtime.__init__

    def init(self: mcp_runtime.Runtime) -> None:
        original(self)
        created.append(self)

    monkeypatch.setattr(mcp_runtime.Runtime, "__init__", init)
    return created


class _TaskResult(Result):
    model_config = ConfigDict(extra="allow")
    result_type: Literal["task"] = "task"
    task_id: str
    status: str


class _Tasks(ClientExtension):
    """A fake 2026-07-28 Tasks client that leaves polling to the test."""

    identifier = EXTENSION

    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []

    def claims(self) -> list[ResultClaim[Any]]:
        return [ResultClaim(result_type="task", model=_TaskResult, resolve=self._resolve)]

    async def _resolve(self, result: _TaskResult, _ctx: ClaimContext) -> CallToolResult:
        self.created.append(result.model_dump(by_alias=True, mode="json"))
        # Stands in for the result a real host would poll for; only wait returns tasks.
        placeholder: dict[str, Any] = {
            "reason": "wait_elapsed",
            "pending_ids": [],
            "all_finished": False,
            "updates": [],
            "rounds": [],
        }
        return CallToolResult(
            content=[TextContent(type="text", text="task")], structured_content=placeholder
        )


class _Params(RequestParams):
    model_config = ConfigDict(extra="allow")


async def _raw(client: Client, method: str, params: dict[str, Any]) -> dict[str, Any]:
    request = Request[_Params, str](method=method, params=_Params.model_validate(params))
    adapter: Any = TypeAdapter(dict[str, Any])
    return cast(dict[str, Any], await client.session.send_request(request, adapter))


@asynccontextmanager
async def _client(
    tasks: _Tasks | None = None, *, mode: str = "2026-07-28"
) -> AsyncGenerator[Client]:
    async with Client(mcp, mode=mode, extensions=[tasks] if tasks else None) as client:
        yield client


def _data(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    return cast(dict[str, Any], result.structured_content)


async def _start(client: Client, tmp_path: Path, flag: Path) -> str:
    started = _data(
        await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": f"WAIT:{flag}"}],
                "cwd": str(tmp_path),
            },
        )
    )
    return cast(str, started["invocation_id"])


async def _until(check: Callable[[], Awaitable[dict[str, Any] | None]]) -> dict[str, Any]:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if (found := await check()) is not None:
            return found
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


async def _until_value[T](check: Callable[[], T | None]) -> T:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if (found := check()) is not None:
            return found
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


async def _completed(client: Client, task_id: str) -> dict[str, Any]:
    async def check() -> dict[str, Any] | None:
        got = await _raw(client, "tasks/get", {"taskId": task_id})
        return got if got["status"] != "working" else None

    return await _until(check)


async def _wait_schema() -> Validator:
    tools = {tool.name: tool for tool in await MCPServer.list_tools(mcp)}
    schema = tools["wait"].output_schema
    assert schema is not None
    return Draft202012Validator(schema)


@pytest.mark.parametrize(
    "host,cap",
    [("claude", 36000), ("codex", 16000), ("antigravity", 8000), ("pi", 8000), (None, 8000)],
)
@pytest.mark.asyncio
async def test_report_host_budget(
    host: Any, cap: int, runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_runtime, "HOST", Host(host, "env") if host else Host())
    async with Client(mcp):
        ctx = cast(
            Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=runtimes[0]))
        )
        # One body just under the cap arrives whole. One just over it is paged within the cap.
        for body in ("文" * ((cap - 700) // 3), "文" * (cap // 3)):
            payload: WaitPayload = {
                "reason": "ready",
                "updates": [
                    {
                        "invocation_id": "task",
                        "status": "succeeded",
                        "reason": "finished",
                        "output": body,
                        "elapsed_ms": 123,
                        "model": "secret",
                        "swarm": {"children": [{}]},
                    }
                ],
                "rounds": [],
                "pending_ids": [],
                "all_finished": True,
            }
            budget_wait(payload, DEFAULT_WAIT_DELIVERY, None, ctx)
            row = payload["updates"][0]
            assert row.get("elapsed_ms") == 123 and "swarm" not in row and "model" not in row
            assert bool(payload.get("cursor")) == (len(body) * 3 >= cap - 2)
            size = len(compact_json(without_empty_fields(payload)).encode())
            assert cap - 2048 < size <= cap
            assert "attachment_path" not in row and "conclusion" not in row and "toc" not in row


@pytest.mark.asyncio
@pytest.mark.parametrize("detail", ["auto", "full"])
async def test_report_cursor_restarts_and_preserves_text(
    tmp_path: Path, detail: str, runtimes: list[mcp_runtime.Runtime]
) -> None:
    body = (
        "开头\n\n"
        + ("中文🙂\n" * 1500)
        + "\n"
        + chr(96) * 3
        + "python\n"
        + 'a"\\🙂' * 4200
        + "\n"
        + chr(96) * 3
    )
    done = tmp_path / "done"
    async with Client(mcp) as client:
        handle = await _start(client, tmp_path, done)
        conversations = runtimes[0].conversations
        cid, tid = conversations.task_invocations[handle]
        saved = next(t for t in conversations.records[cid].state.tasks if t.id == tid)
        saved.bot, saved.swarm_role = "analyst", "sub_boss"
        done.write_text("RESULT:" + body, encoding="utf-8")
        first = _data(await client.call_tool("wait", {"ids": [handle], "detail": detail}))
        assert first["updates"][0]["part"] == 1
        assert "cursor" in first and first["cursor"] in first["next"]
        assert (
            await client.call_tool("wait", {"cursor": first["cursor"], "manager_session_id": "   "})
        ).is_error
        assert not _data(await client.call_tool("list_invocations", {}))["restart_safe"]
    async with client_after_startup() as client:
        cursor = first["cursor"]
        prefix, ref = cursor.rsplit("@", 1)
        changed = prefix + "@" + ("1" if ref[0] == "0" else "0") + ref[1:]
        mismatch = await client.call_tool("wait", {"cursor": changed})
        assert mismatch.is_error and "version mismatch" in str(mismatch.content)
        for invalid in (
            {"cursor": cursor, "manager_session_id": "wrong"},
            {"cursor": cursor + "!"},
        ):
            assert (await client.call_tool("wait", invalid)).is_error
        repeated = _data(await client.call_tool("wait", {"cursor": cursor}))
        assert repeated == _data(await client.call_tool("wait", {"cursor": cursor}))
        data = first
        rows = [first["updates"][0]]
        while cursor:
            reply = await client.call_tool("wait", {"cursor": cursor})
            assert len(cast(TextContent, reply.content[0]).text.encode()) <= 8000
            data = _data(reply)
            rows.extend(data["updates"])
            cursor = data.get("cursor")
        assert [row["part"] for row in rows] == list(range(1, len(rows) + 1))
        assert all(row["parts"] == len(rows) and row["invocation_id"] == handle for row in rows)
        assert "".join(row["output"] for row in rows) == body
        # Pages rebuilt from the saved history name what a resume needs, as the first one did.
        assert all(row["bot"] == "analyst" for row in rows)
        assert all(row["swarm_role"] == "sub_boss" for row in rows[1:])
        assert data["all_finished"]
        assert _data(await client.call_tool("list_invocations", {}))["restart_safe"]


@pytest.mark.asyncio
async def test_report_then_metadata_keeps_next_and_session(
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    async with Client(mcp):
        ctx = cast(
            Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=runtimes[0]))
        )
        body = "测" * 5000
        payload: WaitPayload = {
            "reason": "ready",
            "updates": [
                {"invocation_id": "a", "status": "succeeded", "output": body},
                {
                    "invocation_id": "b",
                    "status": "running",
                    "worker_asks": [{"question": str(i) + "?" * 3000} for i in range(5)],
                },
            ],
            "rounds": [],
            "pending_ids": ["b"],
            "all_finished": False,
            "next": "resume batch b",
        }
        budget_wait(payload, DEFAULT_WAIT_DELIVERY, "manager", ctx)
        result = ""
        while True:
            result += "".join(u.get("output", "") for u in payload["updates"])
            assert len(compact_json(without_empty_fields(payload)).encode()) <= 8000
            if not (cursor := payload.get("cursor")):
                break
            assert cursor in payload.get("next", "") and "manager_session_id" in payload.get(
                "next", ""
            )
            payload = wait_delivery.wait_page(ctx, "manager", cursor, None)
        assert result == body and payload.get("next") == "resume batch b"
        assert not payload["all_finished"]


@pytest.mark.asyncio
async def test_mixed_report_keeps_meeting_budget(
    runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    async with Client(mcp):
        ctx = cast(
            Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=runtimes[0]))
        )
        payload = cast(
            WaitPayload,
            {
                "reason": "ready",
                "updates": [{"invocation_id": "a", "status": "succeeded", "output": "task"}],
                "rounds": [
                    {
                        "round_id": "r",
                        "group_id": "g",
                        "status": "finished",
                        "elapsed_ms": 50,
                        "entries": [],
                        "seats": [
                            {
                                "seat_id": "s",
                                "status": "succeeded",
                                "model": "hidden",
                                "output": "answer",
                            }
                        ],
                    }
                ],
                "pending_ids": [],
                "all_finished": True,
            },
        )
        budget_wait(payload, wait_delivery.WaitDelivery(max_chars=6), None, ctx)
        assert "elapsed_ms" not in payload["rounds"][0]
        assert "model" not in payload["rounds"][0]["seats"][0]
        assert payload["rounds"][0]["seats"][0].get("output") == "answer"
        assert not payload["updates"]
        page = wait_delivery.wait_page(ctx, None, payload.get("cursor", ""), None)
        assert page["updates"][0].get("output") == "task"


@pytest.mark.asyncio
async def test_report_preserves_action_fields_and_conflicts(
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    async with Client(mcp):
        ctx = cast(
            Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=runtimes[0]))
        )
        alert = {"code": "stop", "message": "denied"}
        conflicts = [{"path": "same.py", "invocation_ids": ["a", "b"]}]
        follow = [{"kind": "task", "id": "old", "status": "cancelled"}]
        prompt = {"prompt_id": "p", "kind": "permission", "tool_name": "Edit"}
        ask = {"ask_id": "q", "question": "which?"}
        payload = cast(
            WaitPayload,
            {
                "reason": "ready",
                "pending_ids": ["live"],
                "all_finished": False,
                "rounds": [],
                "file_conflicts": conflicts,
                "follow_up": follow,
                "updates": [
                    {
                        "invocation_id": "live",
                        "status": "running",
                        "reason": "prompt_pending",
                        "prompts": [prompt],
                        "worker_asks": [ask],
                    },
                    {
                        "invocation_id": "a",
                        "status": "failed",
                        "error": alert,
                        "warnings": ["original"],
                    },
                    {"invocation_id": "b", "status": "cancelled", "error": alert},
                    {"invocation_id": "c", "status": "blocked", "error": alert},
                    {
                        "invocation_id": "clean",
                        "status": "succeeded",
                        "isolation": {"uncommitted": False},
                    },
                    {
                        "invocation_id": "written",
                        "status": "succeeded",
                        "warnings": ["check"],
                        "isolation": {"uncommitted": True},
                        "output": "长" * 8000,
                    },
                ],
            },
        )
        budget_wait(payload, DEFAULT_WAIT_DELIVERY, None, ctx)
        by_id = {x["invocation_id"]: x for x in payload["updates"]}
        assert by_id["live"].get("prompts") == [prompt] and by_id["live"].get("worker_asks") == [
            ask
        ]
        assert all(by_id[key].get("error") == alert for key in ("a", "b", "c"))
        assert by_id["a"].get("warnings") == ["original"]
        assert "warnings" not in by_id["clean"] and "error" not in by_id["clean"]
        assert by_id["written"].get("warnings") == [
            "check",
            "Write task reported success, but uncommitted changes remain in the directory.",
        ]
        assert payload.get("follow_up") == follow and payload.get("file_conflicts") == conflicts
        assert "isolation" not in by_id["written"]
        output = "".join(row.get("output", "") for row in payload["updates"])
        while cursor := payload.get("cursor"):
            payload = wait_delivery.wait_page(ctx, None, cursor, None)
            output += "".join(row.get("output", "") for row in payload["updates"])
        assert output == "长" * 8000


@pytest.mark.asyncio
async def test_wait_becomes_a_task_and_collects_like_a_blocking_wait(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    tasks = _Tasks()
    flag = tmp_path / "done"
    async with _client(tasks) as client:
        discovered = await _raw(client, "server/discover", {})
        assert discovered["capabilities"]["extensions"] == {EXTENSION: {}}
        started = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "provider": "claude", "prompt": f"WAIT:{flag}"}],
                    "cwd": str(tmp_path),
                },
            )
        )
        assert started["next"] == TASK_WAIT_NEXT
        await client.call_tool("wait", {"seq": 1})
        (created,) = tasks.created
        assert created["status"] == "working"
        assert created["pollIntervalMs"] == 2000 and created["ttlMs"] is None
        assert created["statusMessage"] == "💻 Claude Code is typing away…"
        task_id = created["taskId"]
        runtime = runtimes[0]
        assert runtime.wait_tasks.restart_safe() is False
        assert runtime.active_inbox_waits

        polled = await _raw(client, "tasks/get", {"taskId": task_id})
        assert polled["status"] == "working" and "result" not in polled
        # Another blocking wait is refused while the task holds the inbox.
        refused = _data(await client.call_tool("wait", {}))
        assert refused["reason"] == "already_waiting"
        assert refused["next"] == TASK_ALREADY_WAITING

        body = "## Summary\nConclusion: 完成\n\n## Evidence\n" + "字" * 2800
        flag.write_text(f"RESULT:{body}", encoding="utf-8")
        done = await _completed(client, task_id)
        assert done["status"] == "completed"
        assert done["statusMessage"] == "✨ Claude Code turned in the work — handing it over…"
        payload = done["result"]["structuredContent"]
        (await _wait_schema()).validate(payload)
        assert payload["reason"] == "ready" and payload["all_finished"] is False
        assert payload["seq"] == 1
        assert payload["updates"][0]["invocation_id"] == started["invocation_id"]
        assert payload["updates"][0]["status"] == "succeeded"
        assert "attachment_path" not in payload["updates"][0]
        last = payload
        output = payload["updates"][0]["output"]
        while last.get("cursor"):
            last = _data(await client.call_tool("wait", {"cursor": last["cursor"]}))
            output += last["updates"][0]["output"]
        assert last["all_finished"] and output == body
        card = _data(
            await client.call_tool("wait", {"ids": [started["invocation_id"]], "detail": "card"})
        )
        assert Path(card["updates"][0]["attachment_path"]).read_text(encoding="utf-8") == body
        assert card["updates"][0]["toc"] == [
            {"section_id": "s1", "heading": "Summary", "line_start": 1, "line_end": 3},
            {"section_id": "s2", "heading": "Evidence", "line_start": 4, "line_end": 5},
        ]
        assert done["result"]["isError"] is False
        assert len(done["result"]["content"][0]["text"].encode("utf-8")) <= 8000
        # Repeated polls answer the same result; the end was delivered once.
        assert await _raw(client, "tasks/get", {"taskId": task_id}) == done
        assert _data(await client.call_tool("wait", {}))["reason"] == "nothing_pending"
        assert runtime.wait_tasks.restart_safe() is True
        # Cancelling an ended task keeps its end.
        assert _strip(await _raw(client, "tasks/cancel", {"taskId": task_id})) == {}
        assert (await _raw(client, "tasks/get", {"taskId": task_id}))["status"] == "completed"


@pytest.mark.asyncio
async def test_wait_fits_two_ready_tasks_and_reuses_the_markdown_attachment(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.transport import attachments

    body = "## Summary\nConclusion: 完成\n\n## Evidence\n" + "字" * 1650 + '"\\\n'
    flags = [tmp_path / f"done-{index}" for index in range(2)]
    async with Client(mcp) as client:
        handles = [await _start(client, tmp_path, flag) for flag in flags]
        for flag in flags:
            flag.write_text(f"RESULT:{body}", encoding="utf-8")
        await runtimes[0].manager.wait(handles[0])
        result = await runtimes[0].manager.wait(handles[1])
        assert result is not None
        actual = result.output
        arguments: dict[str, Any] = {"ids": handles, "wait_seconds": 0, "seq": 1}
        reply = await client.call_tool("wait", arguments)
        assert len(cast(TextContent, reply.content[0]).text.encode("utf-8")) <= 8000
        first = _data(reply)
        assert first["remaining"] == 1 and first["cursor"] in first["next"]
        (inline,) = first["updates"]
        last = _data(await client.call_tool("wait", {"cursor": first["cursor"]}))
        (second,) = last["updates"]
        assert inline["output"] == second["output"] == actual
        assert last["all_finished"] and "cursor" not in last
        for index, item in enumerate((inline, second)):
            assert item["session_id"] == f"sess-done-{index}" and item["elapsed_ms"] >= 0
            assert set(item) == {
                "title",
                "invocation_id",
                "message_id",
                "session_id",
                "elapsed_ms",
                "status",
                "output",
            }
        monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
        tray_inline, attached = _data(await client.call_tool("wait", arguments))["updates"]
        assert tray_inline["output"] == actual
        monkeypatch.delenv("AGENTNAVE_TRAY_PRIVATE_CLIENT")
        arguments["detail"] = "card"
        assert "output" not in attached
        assert attached["conclusion"] == "完成" and attached["total_chars"] == len(actual)
        path = Path(attached["attachment_path"])
        assert path.is_absolute() and path.read_bytes() == actual.encode("utf-8")
        assert "toc" not in inline and len(attached["toc"]) == 2
        for index, update in enumerate((tray_inline, attached)):
            assert update["identity"].keys() == {"handle"}
            assert update["session_id"] == f"sess-done-{index}"
            assert {
                "model",
                "effort",
                "defaults_applied",
                "elapsed_ms",
                "progress_heads",
                "omitted_sections",
            }.isdisjoint(update)

        def fail_write(_path: Path, _data: bytes) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(attachments, "write_file", fail_write)
        repeated = _data(
            await client.call_tool("wait", arguments | {"seq": 2, "ids": handles[1:]})
        )["updates"][0]
        assert repeated["attachment_path"] == str(path)
        reversed_reply = _data(await client.call_tool("wait", arguments | {"ids": handles[::-1]}))
        fallback = reversed_reply["updates"][1]
        assert "attachment_path" not in fallback and "read_conversation" in fallback["output_note"]
        message_id = fallback["message_id"]
        saved = _data(
            await client.call_tool(
                "read_conversation",
                {
                    "conversation_id": message_id.split(":", 1)[0],
                    "refs": [message_id],
                },
            )
        )
        assert saved["items"][0]["text"] == actual


@pytest.mark.asyncio
async def test_wait_card_and_outline_project_line_ranges_from_the_original_attachment(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    body = (
        "## 现象\n第一次启动较慢。\n\n同段其余细节。\n\n"
        + "".join(f"## 证据 {number}\n{number} {'字' * 80}\n\n" for number in range(9))
        + "## 最后\n原始结尾"
    )
    flag = tmp_path / "finished"
    async with Client(mcp) as client:
        handle = await _start(client, tmp_path, flag)
        flag.write_text(f"RESULT:{body}", encoding="utf-8")
        await runtimes[0].manager.wait(handle)
        args = {"ids": [handle], "wait_seconds": 0}
        inline = _data(await client.call_tool("wait", args))["updates"][0]
        assert inline["output"] == body and "attachment_path" not in inline

        for detail in ("card", "outline"):
            payload = _data(await client.call_tool("wait", args | {"detail": detail}))
            update = payload["updates"][0]
            assert "output" not in update and "cursor" not in payload
            if detail == "card":
                assert update["summary_source"] == "derived"
                assert update["conclusion"] == "第一次启动较慢。"
            else:
                assert "conclusion" not in update and "summary_source" not in update
            saved = Path(update["attachment_path"]).read_bytes()
            assert saved == body.encode("utf-8") and update["total_chars"] == len(body)
            lines = saved.decode("utf-8").splitlines(keepends=True)
            assert len(update["toc"]) == 8
            section_texts = [body.split("## 证据 0", 1)[0]] + [
                f"## 证据 {number}\n{number} {'字' * 80}\n\n" for number in range(7)
            ]
            start = 1
            for number, (section, expected) in enumerate(
                zip(update["toc"], section_texts, strict=True), 1
            ):
                end = start + len(expected.splitlines()) - 1
                assert section == {
                    "section_id": f"s{number}",
                    "heading": expected.splitlines()[0].removeprefix("## "),
                    "line_start": start,
                    "line_end": end,
                }
                assert "".join(lines[start - 1 : end]) == expected
                start = end + 1


@pytest.mark.asyncio
async def test_wait_drops_catalog_when_required_fields_fill_the_page(
    runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    def written(*_args: object) -> None:
        return None

    monkeypatch.setattr(wait_delivery, "_write", written)
    async with Client(mcp):
        ctx = cast(
            Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=runtimes[0]))
        )
        summary = "已确认结果。\n\n### 风险\n还有一项待查。"
        body = f"## Summary\n{summary}\n\n" + "".join(
            f"## {number} {'证' * 100}\n{'字' * 400}\n\n" for number in range(8)
        )
        error: InvocationErrorPayload = {"code": "failed", "message": "x" * 7000}
        follow_up: list[FollowUpPayload] = [{"id": "result", "kind": "task", "status": "failed"}]
        payload: WaitPayload = {
            "reason": "ready",
            "pending_ids": [],
            "all_finished": True,
            "updates": [
                {
                    "invocation_id": "result",
                    "status": "failed",
                    "reason": "finished",
                    "message_id": "saved:t:result",
                    "output": body,
                    "error": error,
                },
            ],
            "rounds": [],
            "follow_up": follow_up,
        }
        budget_wait(payload, wait_delivery.WaitDelivery("card"), None, ctx)
        assert len(compact_json(without_empty_fields(payload)).encode("utf-8")) <= 8000
        update = payload["updates"][0]
        assert update.get("error") == error and payload.get("follow_up") == follow_up
        assert Path(update.get("attachment_path", "")).name == "t-result.md"
        assert update.get("total_chars") == len(body) and update.get("conclusion") == summary
        assert "toc" not in update and "cursor" not in payload


@pytest.mark.asyncio
async def test_wait_keeps_row_details_on_rows_shown_when_identities_alone_overflow(
    runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Client(mcp):
        ctx = cast(
            Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=runtimes[0]))
        )
        updates = [
            {
                "invocation_id": f"{number:032d}",
                "status": "failed",
                "error": {"code": "provider_failed", "message": f"failure {number}"},
            }
            for number in range(120)
        ]
        payload = cast(
            WaitPayload,
            {
                "reason": "ready",
                "pending_ids": [],
                "all_finished": True,
                "updates": updates,
                "rounds": [],
            },
        )
        budget_wait(payload, DEFAULT_WAIT_DELIVERY, None, ctx)
        assert len(compact_json(without_empty_fields(payload)).encode("utf-8")) <= 8000
        shown = payload["updates"]
        assert 0 < len(shown) < len(updates) and "cursor" in payload
        # Only the last row shown may lack room for its own error.
        assert all(row.get("error") for row in shown[:-1])

        def written(*_args: object) -> None:
            return None

        monkeypatch.setattr(wait_delivery, "_write", written)
        finished = [
            {
                "invocation_id": f"{number:032d}",
                "status": "succeeded",
                "message_id": f"c{number:031d}:t:{number}",
                "output": "答" * 2000,
            }
            for number in range(120)
        ]
        payload = cast(
            WaitPayload,
            {
                "reason": "ready",
                "pending_ids": [],
                "all_finished": True,
                "updates": finished,
                "rounds": [],
            },
        )
        budget_wait(payload, wait_delivery.WaitDelivery("card"), None, ctx)
        assert len(compact_json(without_empty_fields(payload)).encode("utf-8")) <= 8000
        shown = payload["updates"]
        assert 0 < len(shown) < len(finished) and "cursor" in payload
        assert all(row.get("attachment_path") for row in shown[:-1])

        # Optional background_reply never adds a cursor page or steals page-1 slots in spill_required.
        tight = [
            {
                "invocation_id": f"{number:032d}",
                "status": "running",
                "reason": "execution_blocked",
                "error": {"code": "background_tasks_pending", "message": "x" * 110},
                **({"background_reply": "答" * 1400} if number == 0 else {}),
            }
            for number in range(20)
        ]
        payload = cast(
            WaitPayload,
            {
                "reason": "ready",
                "pending_ids": [],
                "all_finished": False,
                "updates": tight,
                "rounds": [],
            },
        )
        budget_wait(payload, DEFAULT_WAIT_DELIVERY, None, ctx)
        assert len(compact_json(without_empty_fields(payload)).encode("utf-8")) <= 8000
        assert len(payload["updates"]) == 20 and "cursor" not in payload
        assert "background_reply" not in payload["updates"][0]

        def crowded(with_preview: bool) -> WaitPayload:
            rows = [
                {
                    "invocation_id": f"{number:032d}",
                    "status": "running",
                    "reason": "execution_blocked",
                    "error": {"code": "progress_stalled", "message": "stalled"},
                    **({"background_reply": "答" * 1400} if with_preview and number == 0 else {}),
                }
                for number in range(95)
            ]
            item = cast(
                WaitPayload,
                {
                    "reason": "ready",
                    "pending_ids": [],
                    "all_finished": False,
                    "updates": rows,
                    "rounds": [],
                },
            )
            budget_wait(item, DEFAULT_WAIT_DELIVERY, None, ctx)
            return item

        with_preview, baseline = crowded(True), crowded(False)
        assert len(with_preview["updates"]) == len(baseline["updates"])
        assert "background_reply" not in with_preview["updates"][0]


@pytest.mark.asyncio
async def test_wait_prioritizes_questions_and_pages_oversized_prompt_details(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    done = tmp_path / "done"
    async with Client(mcp) as client:
        finished = await _start(client, tmp_path, done)
        waiting = await _start(client, tmp_path, tmp_path / "hold")
        done.write_text("RESULT:" + "文" * 1650, encoding="utf-8")
        manager = runtimes[0].manager
        await manager.wait(finished)
        waiting_run = manager._records[waiting]  # pyright: ignore[reportPrivateUsage]
        prompt = NativePrompt(
            "p" * 32,
            "question",
            "AskUserQuestion",
            questions=[{"question": "选" * 1100, "options": ["A", "B"]}],
        )
        large = NativePrompt(
            "q" * 32, "question", "AskUserQuestion", questions=[{"question": "补" * 3800}]
        )
        waiting_run.prompts.receive(prompt)
        waiting_run.prompts.receive(large)
        waiting_run.attention_event.set()
        reply = await client.call_tool(
            "wait", {"ids": [finished, waiting], "wait_seconds": 0, "detail": "card"}
        )
        assert len(cast(TextContent, reply.content[0]).text.encode("utf-8")) <= 8000
        payload = _data(reply)
        terminal, running = payload["updates"]
        assert Path(terminal["attachment_path"]).is_file()
        assert running["prompts"] == [prompt.payload()]
        cursor = payload.get("cursor")
        fragments: list[str] = []
        while cursor:
            page = await client.call_tool("wait", {"cursor": cursor})
            assert len(cast(TextContent, page.content[0]).text.encode("utf-8")) <= 8000
            content = _data(page)
            fragments.extend(
                item["json_fragment"]
                for item in content["transport_items"]
                if "json_fragment" in item
            )
            cursor = content.get("cursor")
        assert json.loads("".join(fragments)) == {
            "invocation_id": waiting,
            "prompts": [large.payload()],
        }


@pytest.mark.asyncio
async def test_direct_wait_counts_the_dispatch_receipt(tmp_path: Path) -> None:
    flag = tmp_path / "done"
    # The body fits alone but not with both the dispatch and wait metadata.
    body = "字" * 2500
    flag.write_text(f"RESULT:{body}", encoding="utf-8")
    async with Client(mcp) as client:
        answer = await client.call_tool(
            "start_agent",
            dispatch_args(
                {
                    "provider": "claude",
                    "cwd": str(tmp_path),
                    "prompt": f"WAIT:{flag}",
                    "provider_options": {"model": "test-model", "effort": "low"},
                    "wait": True,
                }
            ),
        )
        assert len(cast(TextContent, answer.content[0]).text.encode("utf-8")) <= 8000
        payload = _data(answer)
        assert payload["model"] == "test-model" and payload["effort"] == "low"
        wait = payload["wait"]
        output = ""
        while True:
            for update in wait["updates"]:
                assert update["invocation_id"] == payload["invocation_id"]
                assert (
                    "model" not in update
                    and "effort" not in update
                    and "attachment_path" not in update
                )
                output += update["output"]
            if not wait.get("cursor"):
                break
            wait = _data(await client.call_tool("wait", {"cursor": wait["cursor"]}))
        assert output == body and wait["all_finished"]


def _strip(reply: dict[str, Any]) -> dict[str, Any]:
    """The reply without the fields the SDK stamps on every 2026-07-28 result."""
    return {k: v for k, v in reply.items() if k not in ("_meta", "resultType")}


@pytest.mark.asyncio
async def test_cancel_only_stops_waiting(tmp_path: Path) -> None:
    tasks = _Tasks()
    flag = tmp_path / "done"
    async with _client(tasks) as client:
        handle = await _start(client, tmp_path, flag)
        await client.call_tool("wait", {"ids": [handle]})
        task_id = tasks.created[0]["taskId"]
        assert _strip(await _raw(client, "tasks/cancel", {"taskId": task_id})) == {}
        assert (await _raw(client, "tasks/get", {"taskId": task_id}))["status"] == "cancelled"
        running = _data(await client.call_tool("wait", {"ids": [handle], "wait_seconds": 0}))
        assert running["updates"][0]["status"] == "running"
        flag.touch()

        async def ended() -> dict[str, Any] | None:
            got = _data(await client.call_tool("wait", {"wait_seconds": 0}))
            return got if got["reason"] == "ready" else None

        # Nothing was consumed: the end still arrives through the inbox.
        received = await _until(ended)
        assert received["updates"][0]["status"] == "succeeded"
        assert _strip(await _raw(client, "tasks/cancel", {"taskId": task_id})) == {}
        assert (await _raw(client, "tasks/get", {"taskId": task_id}))["status"] == "cancelled"


@pytest.mark.asyncio
async def test_unknown_task_ids_and_legacy_connections(tmp_path: Path) -> None:
    async with _client(_Tasks()) as client:
        with pytest.raises(MCPError) as unknown:
            await _raw(client, "tasks/get", {"taskId": "missing"})
        assert unknown.value.code == -32602
        assert "Call wait again" in unknown.value.error.message
        with pytest.raises(MCPError) as cancelled:
            await _raw(client, "tasks/cancel", {"taskId": "missing"})
        assert cancelled.value.code == -32602
    async with _client(mode="legacy") as client:
        with pytest.raises(MCPError) as legacy:
            await _raw(client, "tasks/get", {"taskId": "missing"})
        assert legacy.value.code == -32601


@pytest.mark.asyncio
async def test_waits_stay_synchronous_without_the_extension_or_when_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = _Tasks()
    async with _client(tasks) as client:
        handle = await _start(client, tmp_path, tmp_path / "never")
        peek = _data(await client.call_tool("wait", {"ids": [handle], "wait_seconds": 0}))
        assert peek["reason"] == "wait_elapsed"
        quick = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "provider": "claude", "prompt": "OK"}],
                    "cwd": str(tmp_path),
                },
            )
        )
        ids = [quick["invocation_id"]]

        async def finished() -> dict[str, Any] | None:
            got = _data(await client.call_tool("wait", {"ids": ids, "wait_seconds": 0}))
            return got if got["updates"][0]["status"] != "running" else None

        await _until(finished)
        # Ready on the first pass: answered at once, no task.
        ready = _data(await client.call_tool("wait", {"ids": ids}))
        assert ready["reason"] == "ready"
        assert (await client.call_tool("wait", {"ids": ["unknown"]})).is_error
        assert tasks.created == []
        await client.call_tool("cancel", {"id": handle})

    flag = tmp_path / "plain"
    async with _client() as client:
        handle = await _start(client, tmp_path, flag)
        asyncio.get_running_loop().call_later(0.3, flag.touch)
        plain = _data(await client.call_tool("wait", {"ids": [handle]}))
        assert plain["reason"] == "ready"

    monkeypatch.setattr(t3, "current_t3_mode", _t3_main)
    flag = tmp_path / "t3"
    async with _client(tasks) as client:
        handle = await _start(client, tmp_path, flag)
        asyncio.get_running_loop().call_later(0.3, flag.touch)
        in_t3 = _data(await client.call_tool("wait", {"ids": [handle]}))
        assert in_t3["reason"] == "ready"
    assert tasks.created == []


def _t3_main(_host: object) -> str:
    return "main"


def _wait_args(tmp_path: Path, *flags: Path) -> dict[str, Any]:
    return {
        "tasks": [
            {"role": "check", "provider": "claude", "prompt": f"WAIT:{flag}"} for flag in flags
        ],
        "cwd": str(tmp_path),
        "wait": True,
    }


@pytest.mark.asyncio
async def test_dispatch_wait_becomes_a_task_that_gathers_every_task(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = _Tasks()
    first, second = tmp_path / "first", tmp_path / "second"
    async with _client(tasks) as client:
        await client.call_tool("start_agent", _wait_args(tmp_path, first, second))
        (created,) = tasks.created
        task_id = created["taskId"]
        assert created["status"] == "working"
        assert runtimes[0].wait_tasks.restart_safe() is False
        # One end is not enough: the task waits for both, and nothing is consumed meanwhile.
        first.touch()
        manager = runtimes[0].manager
        await _until_value(lambda: any(item.status for item in manager.list_invocations()) or None)
        await asyncio.sleep(0.2)
        partial = await _raw(client, "tasks/get", {"taskId": task_id})
        assert partial["status"] == "working"
        # The status line shows who still works, not a handoff that has not begun.
        assert partial["statusMessage"] == "💻 Claude Code is typing away…"
        body = "字" * 2600
        second.write_text(f"RESULT:{body}", encoding="utf-8")
        done = await _completed(client, task_id)
        assert done["status"] == "completed" and done["result"]["isError"] is False
        assert len(done["result"]["content"][0]["text"].encode("utf-8")) <= 8000
        receipt = done["result"]["structuredContent"]
        handles = [item["invocation_id"] for item in receipt["results"]]
        waited = receipt["wait"]
        assert waited["pending_ids"] == [] and waited["cursor"] in receipt["next"]
        updates = list(waited["updates"])
        while waited.get("cursor"):
            waited = _data(await client.call_tool("wait", {"cursor": waited["cursor"]}))
            updates.extend(waited["updates"])
        assert waited["all_finished"] and "next" not in waited
        assert {update["invocation_id"] for update in updates} == set(handles)
        assert {update["status"] for update in updates} == {"succeeded"}
        assert "".join(u["output"] for u in updates if u["invocation_id"] == handles[1]) == body
        assert _data(await client.call_tool("wait", {}))["reason"] == "nothing_pending"

        # Stopping the task in /tasks only stops waiting; the end still reaches the inbox.
        flag = tmp_path / "stopped"
        await client.call_tool("start_agent", _wait_args(tmp_path, flag))
        stopped = tasks.created[-1]["taskId"]
        assert _strip(await _raw(client, "tasks/cancel", {"taskId": stopped})) == {}
        flag.touch()

        async def ended() -> dict[str, Any] | None:
            got = _data(await client.call_tool("wait", {"wait_seconds": 0}))
            return got if got["reason"] == "ready" else None

        assert (await _until(ended))["updates"][0]["status"] == "succeeded"

    # In T3 the dispatch waits in the call, as without the extension.
    monkeypatch.setattr(t3, "current_t3_mode", _t3_main)
    flag = tmp_path / "t3"
    async with _client(tasks) as client:
        before = len(tasks.created)
        asyncio.get_running_loop().call_later(0.3, flag.touch)
        in_t3 = _data(await client.call_tool("start_agent", _wait_args(tmp_path, flag)))
        assert in_t3["wait"]["updates"][0]["status"] == "succeeded"
        assert len(tasks.created) == before


@pytest.mark.asyncio
async def test_dispatch_wait_does_not_ask_for_a_wait_another_task_covers(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    tasks = _Tasks()
    first, second = tmp_path / "first", tmp_path / "second"
    async with _client(tasks) as client:
        await client.call_tool("start_agent", _wait_args(tmp_path, first))
        await client.call_tool("start_agent", _wait_args(tmp_path, second))
        first_task, second_task = (created["taskId"] for created in tasks.created)
        store = runtimes[0].wait_tasks
        mine, other = store.lookup(first_task), store.lookup(second_task)

        def key_of(session: str | None) -> str | None:
            return session or "this-boss"

        assert store.watched("this-boss", key_of, besides=mine) == set(other.arguments.ids or [])
        # Another boss's task, or one whose lease lapsed, delivers nothing to this boss.
        assert store.watched("another-boss", key_of, besides=mine) == set()
        polled = other.last_poll
        other.last_poll -= mcp_wait_tasks.LEASE_SECONDS + 1
        assert store.watched("this-boss", key_of, besides=mine) == set()
        other.last_poll = polled
        first.touch()
        early = (await _completed(client, first_task))["result"]["structuredContent"]
        assert early["wait"]["all_finished"] is True
        # The second dispatch still runs, but its own task delivers it: no wait again.
        assert early["next"] == TASK_ALREADY_WAITING
        second.touch()
        late = (await _completed(client, second_task))["result"]["structuredContent"]
        assert "next" not in late
        # Without a task that covers it, the receipt asks for a plain wait because this batch
        # itself finished and only an unrelated task remains in the inbox (ADR-0007 2026-12-15).
        third, fourth = tmp_path / "third", tmp_path / "fourth"
        await client.call_tool("start_agent", _wait_args(tmp_path, third))
        await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": f"WAIT:{fourth}"}],
                "cwd": str(tmp_path),
            },
        )
        third.touch()
        alone = (await _completed(client, tasks.created[-1]["taskId"]))["result"]
        assert alone["structuredContent"]["next"] == TASK_WAIT_AGAIN_SHORT
        fourth.touch()


@pytest.mark.asyncio
async def test_dispatch_wait_keeps_gather_only_when_pending_is_batch_only(
    tmp_path: Path,
) -> None:
    tasks = _Tasks()
    first, second = tmp_path / "first", tmp_path / "second"
    async with _client(tasks) as client:
        await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{first}"},
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{second}"},
                ],
                "cwd": str(tmp_path),
                "wait": True,
            },
        )
        first.write_text("FAIL")
        batch_only = (await _completed(client, tasks.created[-1]["taskId"]))["result"]
        assert batch_only["structuredContent"]["next"] == f"{TASK_WAIT_AGAIN} {GATHER_NOTE}"
        second.touch()
        await client.call_tool("wait", {})
        await _completed(client, tasks.created[-1]["taskId"])

        third, fourth, unrelated = tmp_path / "third", tmp_path / "fourth", tmp_path / "unrelated"
        await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": f"WAIT:{unrelated}"}],
                "cwd": str(tmp_path),
            },
        )
        await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{third}"},
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{fourth}"},
                ],
                "cwd": str(tmp_path),
                "wait": True,
            },
        )
        third.write_text("FAIL")
        mixed = (await _completed(client, tasks.created[-1]["taskId"]))["result"]
        assert mixed["structuredContent"]["next"] == TASK_WAIT_AGAIN_SHORT
        fourth.touch()
        unrelated.touch()


@pytest.mark.asyncio
async def test_watch_host_start_agent_wait_true_returns_gather_watch_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _grok_only(name: str) -> bool:
        return name == "grok"

    monkeypatch.setattr(mcp_runtime, "HOST", Host("grok", "env"))
    monkeypatch.setattr(mcp_runtime, "watch_host_cli_supported", _grok_only)
    first, second, unrelated = tmp_path / "first", tmp_path / "second", tmp_path / "unrelated"
    async with _client() as client:
        # Pure batch on a verified watch host: returns immediately with `--gather` watch command.
        batch = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{first}"},
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{second}"},
                ],
                "cwd": str(tmp_path),
                "manager_session_id": "boss-watch",
                "wait": True,
            },
        )
        batch_data = batch.structured_content
        assert batch_data is not None
        assert "wait" not in batch_data
        assert "--gather" in batch_data["next"]
        assert "wait(wait_seconds=0, gather=true)" in batch_data["next"]
        assert "fall back to a blocking wait(gather=true)" in batch_data["next"]

        # Mixed inbox (first/second still running): next falls back to plain watch without --gather.
        mixed = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": f"WAIT:{unrelated}"}],
                "cwd": str(tmp_path),
                "manager_session_id": "boss-watch",
                "wait": True,
            },
        )
        mixed_data = mixed.structured_content
        assert mixed_data is not None
        assert "wait" not in mixed_data
        assert "agentnave.inbox_watch" in mixed_data["next"]
        assert "--gather" not in mixed_data["next"]
        assert "call inbox wait(wait_seconds=0) with" in mixed_data["next"]

        first.touch()
        second.touch()
        unrelated.touch()


@pytest.mark.asyncio
async def test_agy_background_start_agent_wait_true_returns_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.wait_guidance import AGY_WAIT_NEXT, AgyWaitConfig

    def _agy_only(name: str) -> bool:
        return name == "antigravity"

    def _agy_bg() -> AgyWaitConfig:
        return AgyWaitConfig(background_always=True, long_timeout_ready=True)

    monkeypatch.setattr(mcp_runtime, "HOST", Host("antigravity", "env"))
    monkeypatch.setattr(mcp_runtime, "watch_host_cli_supported", _agy_only)
    monkeypatch.setattr(mcp_runtime, "read_agy_wait_config", _agy_bg)
    first, second, unrelated = tmp_path / "first", tmp_path / "second", tmp_path / "unrelated"
    async with _client() as client:
        batch = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{first}"},
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{second}"},
                ],
                "cwd": str(tmp_path),
                "manager_session_id": "boss-agy",
                "wait": True,
            },
        )
        batch_data = batch.structured_content
        assert batch_data is not None
        assert "wait" not in batch_data
        assert batch_data["next"] == f"{AGY_WAIT_NEXT} {GATHER_NOTE}"

        mixed = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "provider": "claude", "prompt": f"WAIT:{unrelated}"}],
                "cwd": str(tmp_path),
                "manager_session_id": "boss-agy",
                "wait": True,
            },
        )
        mixed_data = mixed.structured_content
        assert mixed_data is not None
        assert "wait" not in mixed_data
        assert mixed_data["next"] == AGY_WAIT_NEXT

        first.touch()
        second.touch()
        unrelated.touch()


@pytest.mark.asyncio
async def test_cancelled_synchronous_gather_consumes_nothing(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    async with _client() as client:
        call = asyncio.create_task(
            client.call_tool("start_agent", _wait_args(tmp_path, first, second))
        )
        runtime = await _until_value(lambda: runtimes[0] if runtimes else None)
        await _until_value(lambda: len(runtime.manager.list_invocations()) == 2 or None)
        first.touch()

        def first_ended() -> bool | None:
            ended = [item for item in runtime.manager.list_invocations() if item.status]
            return True if ended else None

        await _until_value(first_ended)
        await asyncio.sleep(0.3)  # the gathering call has seen the first end
        assert runtime.active_waits  # the call still waits for the second
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await _until_value(lambda: not runtime.active_waits or None)
        # Nothing was consumed: the first end still reaches the next wait.
        got = _data(await client.call_tool("wait", {"wait_seconds": 0}))
        assert got["reason"] == "ready"
        assert [update["status"] for update in got["updates"]] == ["succeeded"]
        second.touch()

        async def ended() -> dict[str, Any] | None:
            found = _data(await client.call_tool("wait", {"wait_seconds": 0}))
            return found if found["reason"] == "ready" else None

        assert (await _until(ended))["updates"][0]["status"] == "succeeded"


@pytest.mark.asyncio
async def test_mid_run_events_complete_the_task_and_name_the_member(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    tasks = _Tasks()
    async with _client(tasks) as client:
        handle = await _start(client, tmp_path, tmp_path / "done")
        manager = runtimes[0].manager
        record = manager._records[handle]  # pyright: ignore[reportPrivateUsage]

        await client.call_tool("wait", {"ids": [handle]})
        assert manager.notify_progress_stalled(handle, 400.0)
        stalled = await _completed(client, tasks.created[-1]["taskId"])
        update = stalled["result"]["structuredContent"]["updates"][0]
        assert update["reason"] == "execution_blocked"
        assert update["error"]["code"] == "progress_stalled"
        assert stalled["result"]["structuredContent"]["next"] == TASK_WAIT_AGAIN_SHORT

        await client.call_tool("wait", {"ids": [handle]})
        record.prompts.receive(NativePrompt("p" * 32, "permission", "Bash"))
        record.attention_event.set()
        prompted = await _completed(client, tasks.created[-1]["taskId"])
        assert prompted["result"]["structuredContent"]["updates"][0]["reason"] == "prompt_pending"

        # Delivered but unanswered, the prompt shows in the next task's status line.
        await client.call_tool("wait", {"ids": [handle]})
        assert tasks.created[-1]["statusMessage"] == (
            "🙋 Claude Code raised a hand — waiting for your reply~"
        )
        await client.call_tool("cancel", {"id": handle})
        cancelled = await _completed(client, tasks.created[-1]["taskId"])
        assert cancelled["result"]["structuredContent"]["updates"][0]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_meeting_round_waits_until_review_is_needed(tmp_path: Path) -> None:
    tasks = _Tasks()
    flag = tmp_path / "seat"
    async with _client(tasks) as client:
        group = _data(
            await client.call_tool(
                "run_round",
                {
                    "title": "Review",
                    "cwd": str(tmp_path),
                    "review": True,
                    "members": [{"id": seat, "provider": "claude"} for seat in ("a", "b")],
                },
            )
        )
        round_ = _data(
            await client.call_tool(
                "run_round",
                {
                    "group_id": group["group_id"],
                    "seats": ["a"],
                    "order": "parallel",
                    "prompt": f"WAIT:{flag}",
                },
            )
        )["round"]
        await client.call_tool("wait", {"ids": [round_["round_id"]]})
        created = tasks.created[-1]
        assert created["statusMessage"] == "💬 1 seat chatting in the meeting room…"
        flag.touch()
        done = await _completed(client, created["taskId"])
        assert done["result"]["structuredContent"]["rounds"][0]["reason"] == "review_needed"


@pytest.mark.asyncio
async def test_lease_releases_the_inbox_and_overdue_tasks_end(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_wait_tasks, "LEASE_SECONDS", 0.2)
    monkeypatch.setattr(mcp_wait_tasks, "_TICK_SECONDS", 0.05)
    tasks = _Tasks()
    async with _client(tasks) as client:
        handle = await _start(client, tmp_path, tmp_path / "never")
        await client.call_tool("wait", {})
        task_id = tasks.created[-1]["taskId"]
        runtime = runtimes[0]
        assert runtime.active_inbox_waits
        await asyncio.sleep(0.6)
        # Nobody polled: the inbox is free again and the relay may swap servers.
        assert not runtime.active_inbox_waits
        assert runtime.wait_tasks.restart_safe() is True
        assert (await _raw(client, "tasks/get", {"taskId": task_id}))["status"] == "working"
        assert runtime.active_inbox_waits
        assert runtime.wait_tasks.restart_safe() is False

        monkeypatch.setattr(mcp_wait_tasks, "ORPHAN_SECONDS", 0.0)
        overdue = await _raw(client, "tasks/get", {"taskId": task_id})
        assert overdue["status"] == "completed"
        payload = overdue["result"]["structuredContent"]
        assert payload["reason"] == "wait_elapsed"
        assert payload["next"] == TASK_WAIT_AGAIN_SHORT
        assert not runtime.active_inbox_waits
        await client.call_tool("cancel", {"id": handle})


def test_status_line_priorities_in_both_languages() -> None:
    working = WaitScan(working=["Codex", "Claude", "GPT"], meeting_seats=2)
    assert status_message(working, "zh") == "💻 Codex 等 3 位员工 在忙，另有会议讨论中…"
    assert status_message(WaitScan(working=["Codex"]), "zh") == "💻 Codex 正在工位敲键盘…"
    assert status_message(WaitScan(working=["Codex", "Claude"]), "zh") == (
        "💻 Codex、Claude 正在工位敲键盘…"
    )
    assert status_message(WaitScan(working=["Codex", "Claude", "GPT"]), "zh") == (
        "💻 Codex 等 3 位员工正在赶活…"
    )
    assert status_message(WaitScan(meeting_seats=3), "zh") == "💬 3 位席位正在会议室讨论…"
    stuck = WaitScan(working=["Codex"], stalled=["GPT"])
    assert status_message(stuck, "zh") == "👀 GPT 好像卡壳了，正催你看看…"
    asking = WaitScan(stalled=["GPT"], prompts=["Claude"])
    assert status_message(asking, "zh") == "🙋 Claude 举手等你回话～"
    ready = WaitScan(ready=True, ready_names=["Codex"], prompts=["Claude"])
    assert status_message(ready, "zh") == "✨ Codex 交卷啦，正在递结果…"
    assert status_message(WaitScan(ready=True), "zh") == "✨ 有人交卷啦，正在递结果…"

    assert status_message(WaitScan(working=["Codex", "Claude"]), "en") == (
        "💻 Codex & Claude are typing away…"
    )
    assert status_message(WaitScan(working=["Codex", "Claude", "GPT"]), "en") == (
        "💻 Codex + 2 more typing away…"
    )
    assert status_message(WaitScan(meeting_seats=3), "en") == (
        "💬 3 seats chatting in the meeting room…"
    )
    assert status_message(WaitScan(stalled=["Codex"]), "en") == (
        "👀 Codex looks stuck — needs a quick look…"
    )
    assert status_message(WaitScan(ready=True, ready_names=["Codex"]), "en") == (
        "✨ Codex turned in the work — handing it over…"
    )


def test_language_follows_the_process_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("LC_MESSAGES", "zh_CN.UTF-8")
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    assert detect_language() == "zh"
    monkeypatch.delenv("LC_MESSAGES")
    assert detect_language() == "en"
    monkeypatch.setenv("LC_ALL", "zh_TW.UTF-8")
    assert detect_language() == "zh"
    # Windows UCRT locale names such as "Chinese (Simplified)_China" when LANG/LC_* are unset.
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(wait_task_status.sys, "platform", "win32")
    for win_locale, expected in (
        ("Chinese (Simplified)_China", "zh"),
        ("Chinese (Traditional)_Taiwan", "zh"),
        ("Chinese_China", "zh"),
        ("English_United States", "en"),
    ):
        monkeypatch.setattr(
            wait_task_status.locale, "getlocale", lambda loc=win_locale: (loc, "936")
        )
        assert detect_language() == expected


@pytest.mark.asyncio
async def test_cancelling_in_flight_tasks_get_does_not_drop_collected_result(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Peer cancellation mid-finish_wait must not drop items probe_wait already consumed."""
    import anyio

    from agentnave import mcp_tasks

    tasks = _Tasks()
    gate = tmp_path / "go"
    original_finish = mcp_tasks.finish_wait
    entered = asyncio.Event()
    proceed = asyncio.Event()

    async def slow_finish(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await proceed.wait()
        return await original_finish(*args, **kwargs)

    async with _client(tasks) as client:
        handle = await _start(client, tmp_path, gate)
        await client.call_tool("wait", {})
        task_id = tasks.created[-1]["taskId"]
        store = runtimes[0].wait_tasks
        gate.write_text("done", encoding="utf-8")
        deadline = time.monotonic() + 5.0
        while not store.lookup(task_id).ready:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)

        monkeypatch.setattr(mcp_tasks, "finish_wait", slow_finish)
        cancelled = False

        async def cancelled_get() -> None:
            nonlocal cancelled
            with anyio.CancelScope() as scope:

                async def cancel_once_collecting() -> None:
                    await entered.wait()
                    scope.cancel()
                    proceed.set()

                trigger = asyncio.create_task(cancel_once_collecting())
                try:
                    await store.get(task_id)
                    await anyio.sleep(0)
                finally:
                    await trigger
            cancelled = scope.cancelled_caught

        await cancelled_get()
        assert cancelled is True
        # The shielded collect() still completed and cached the result for the next poll.
        completed = await _raw(client, "tasks/get", {"taskId": task_id})
        assert completed["status"] == "completed"
        payload = completed["result"]["structuredContent"]
        assert payload["updates"][0]["invocation_id"] == handle
        assert payload["updates"][0]["output"] == "ok"


@pytest.mark.asyncio
async def test_claude_disable_mcp_task_background_keeps_task_contract_with_foreground_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("DISABLE_MCP_TASK_BACKGROUND", "1")
    tasks = _Tasks()
    first, second = tmp_path / "first", tmp_path / "second"
    async with _client(tasks) as client:
        started = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{first}"},
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{second}"},
                    ],
                    "cwd": str(tmp_path),
                },
            )
        )
        assert started["next"] == TASK_FOREGROUND_WAIT_NEXT
        await client.call_tool("wait", {"seq": 1})
        task_id = tasks.created[-1]["taskId"]
        first.touch()
        done = await _completed(client, task_id)
        payload = done["result"]["structuredContent"]
        assert payload["reason"] == "ready"
        assert payload["all_finished"] is False
        assert payload["next"] == f"{TASK_FOREGROUND_WAIT_AGAIN_SHORT} Next wait: seq=2."
        # Request-level cancel contract still works cleanly.
        await client.call_tool("wait", {"seq": 2})
        second_task_id = tasks.created[-1]["taskId"]
        assert _strip(await _raw(client, "tasks/cancel", {"taskId": second_task_id})) == {}
        assert (await _raw(client, "tasks/get", {"taskId": second_task_id}))[
            "status"
        ] == "cancelled"
        second.touch()


async def _start_batch(client: Client, tmp_path: Path, *flags: Path) -> list[str]:
    started = _data(
        await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "provider": "claude", "prompt": f"WAIT:{flag}"}
                    for flag in flags
                ],
                "cwd": str(tmp_path),
            },
        )
    )
    return [item["invocation_id"] for item in started.get("results", [started])]


async def _ended(runtime: mcp_runtime.Runtime, handle: str) -> None:
    def ended() -> bool | None:
        listing = {item.invocation_id: item for item in runtime.manager.list_invocations()}
        return True if listing[handle].status is not None else None

    await _until_value(ended)
    await asyncio.sleep(0.3)  # a gathering wait has seen the end


@pytest.mark.asyncio
async def test_gather_wait_holds_normal_ends_until_the_batch_is_done(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    async with _client() as client:
        handles = await _start_batch(client, tmp_path, first, second)
        runtime = runtimes[0]
        for explicit in (None, handles):
            arguments: dict[str, Any] = {"gather": True}
            if explicit is not None:
                arguments["ids"] = explicit
            call = asyncio.create_task(client.call_tool("wait", arguments))
            if explicit is None:
                first.touch()
                await _ended(runtime, handles[0])
                assert not call.done()  # one normal end does not wake a gather wait
                second.touch()
            got = _data(await call)
            assert got["reason"] == "ready" and got["all_finished"] is True
            assert [u["status"] for u in got["updates"]] == ["succeeded", "succeeded"]
        assert _data(await client.call_tool("wait", {}))["reason"] == "nothing_pending"
        # A task dispatched mid-wait joins an inbox gather wait and is collected with the batch.
        mid_a, mid_b = tmp_path / "mid_a", tmp_path / "mid_b"
        (first_mid,) = await _start_batch(client, tmp_path, mid_a)
        call = asyncio.create_task(client.call_tool("wait", {"gather": True}))
        await asyncio.sleep(0.05)
        (second_mid,) = await _start_batch(client, tmp_path, mid_b)
        mid_a.touch()
        await _ended(runtime, first_mid)
        assert not call.done()
        mid_b.touch()
        got = _data(await call)
        assert {u["invocation_id"] for u in got["updates"]} == {first_mid, second_mid}
        assert got["all_finished"] is True
        with pytest.raises(Exception, match="omit gather"):
            result = await client.call_tool("wait", {"cursor": "0" * 32, "gather": True})
            if result.is_error:
                raise RuntimeError(cast(TextContent, result.content[0]).text)


@pytest.mark.asyncio
async def test_gather_wait_wakes_early_on_a_blocker_or_failure(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    first, second, third = tmp_path / "first", tmp_path / "second", tmp_path / "third"
    async with _client() as client:
        handles = await _start_batch(client, tmp_path, first, second, third)
        runtime = runtimes[0]
        call = asyncio.create_task(client.call_tool("wait", {"gather": True, "seq": 1}))
        first.touch()
        await _ended(runtime, handles[0])
        assert not call.done()
        assert runtime.manager.notify_progress_stalled(handles[1], 400.0)
        got = _data(await call)
        by_id = {update["invocation_id"]: update for update in got["updates"]}
        assert by_id[handles[0]]["status"] == "succeeded"  # collected in the same wake
        assert by_id[handles[1]]["error"]["code"] == "progress_stalled"
        assert handles[2] not in by_id
        assert got["all_finished"] is False
        assert GATHER_NOTE_SHORT in got["next"] and got["next"].endswith("Next wait: seq=2.")

        call = asyncio.create_task(client.call_tool("wait", {"gather": True}))
        third.write_text("FAIL", encoding="utf-8")
        got = _data(await call)
        # A failing CLI wakes the batch at its first blocker or at its failed end.
        (update,) = got["updates"]
        assert update["invocation_id"] == handles[2]
        assert update["status"] == "failed" or update["reason"] == "execution_blocked"
        second.touch()


@pytest.mark.asyncio
async def test_gather_wait_window_ends_without_consuming_normal_ends(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_runtime, "WAIT_SECONDS", 1)
    first, second = tmp_path / "first", tmp_path / "second"
    async with _client() as client:
        handles = await _start_batch(client, tmp_path, first, second)
        first.touch()
        await _ended(runtimes[0], handles[0])
        elapsed = _data(await client.call_tool("wait", {"gather": True}))
        assert elapsed["reason"] == "wait_elapsed"
        assert [u["invocation_id"] for u in elapsed["updates"]] == [handles[1]]
        assert elapsed["pending_ids"] == handles
        # The normal end stayed queued; wait_seconds=0 still takes what is ready now.
        now = _data(await client.call_tool("wait", {"gather": True, "wait_seconds": 0}))
        assert [u["status"] for u in now["updates"]] == ["succeeded"]
        second.touch()
        await client.call_tool("wait", {"ids": [handles[1]]})

        # start_agent(wait=true) elapsing mid-batch also keeps already-ended tasks queued.
        batch_a, batch_b = tmp_path / "batch_a", tmp_path / "batch_b"
        batch_a.touch()
        dispatched = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{batch_a}"},
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{batch_b}"},
                    ],
                    "cwd": str(tmp_path),
                    "wait": True,
                },
            )
        )
        started = [item["invocation_id"] for item in dispatched["results"]]
        waited = dispatched["wait"]
        assert waited["reason"] == "wait_elapsed"
        assert [u["invocation_id"] for u in waited["updates"]] == [started[1]]
        assert waited["pending_ids"] == started
        batch_b.touch()
        gathered = _data(await client.call_tool("wait", {"ids": started, "gather": True}))
        assert [u["status"] for u in gathered["updates"]] == ["succeeded", "succeeded"]


@pytest.mark.asyncio
async def test_gather_wait_task_completes_only_for_the_whole_batch(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    tasks = _Tasks()
    first, second = tmp_path / "first", tmp_path / "second"
    async with _client(tasks) as client:
        handles = await _start_batch(client, tmp_path, first, second)
        await client.call_tool("wait", {"gather": True})
        task_id = tasks.created[-1]["taskId"]
        first.touch()
        await _ended(runtimes[0], handles[0])
        assert (await _raw(client, "tasks/get", {"taskId": task_id}))["status"] == "working"
        second.touch()
        done = (await _completed(client, task_id))["result"]["structuredContent"]
        assert {u["status"] for u in done["updates"]} == {"succeeded"}
        assert len(done["updates"]) == 2 and done["all_finished"] is True


@pytest.mark.asyncio
async def test_worker_asks_and_scores_wake_inbox_events_and_wait_tasks(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    from agentnave.core import WorkerAskNotice
    from agentnave.inbox_events import collect_inbox_state
    from agentnave.wait_gather import gather_ready

    flag = tmp_path / "done"
    async with _client() as client:
        (handle,) = await _start_batch(client, tmp_path, flag)
        runtime = runtimes[0]
        conversations = runtime.conversations
        assert not wait_task_status.scan_wait(conversations, [handle], None).ready
        assert not gather_ready(conversations, [handle], None)
        sidecar = conversations.collab.sidecar
        await conversations.collab.register_worker_channel(
            invocation_id=handle, workspace_id="ws", conversation_id="conv"
        )
        binding = sidecar._bindings[handle]  # pyright: ignore[reportPrivateUsage]
        record = runtime.manager._records[handle]  # pyright: ignore[reportPrivateUsage]
        record.raise_worker_ask(WorkerAskNotice("ask-stale", "Old?", None, "now"))
        assert not wait_task_status.scan_wait(conversations, [handle], None).ready
        assert not gather_ready(conversations, [handle], None)
        record.pending_worker_asks.clear()
        binding.ask_ids.add("ask-1")
        record.raise_worker_ask(WorkerAskNotice("ask-1", "Which file?", None, "now"))
        assert wait_task_status.scan_wait(conversations, [handle], None).ready
        assert gather_ready(conversations, [handle], None)
        (state,) = collect_inbox_state(conversations, set(), set()).values()
        assert [item["kind"] for item in state.items] == ["worker_ask"]
        binding.ask_ids.discard("ask-1")
        record.pending_worker_asks.clear()

        workspace = next(iter(conversations._bosses))  # pyright: ignore[reportPrivateUsage]
        status = {"score-run": "running", "score-err": "error"}

        def inbox(key: str | None) -> list[str]:
            return list(status) if key == workspace else []

        def is_finished(score_id: str) -> bool:
            return status[score_id] != "running"

        def job_status(score_id: str) -> str:
            return status[score_id]

        scores = cast(
            Any, SimpleNamespace(inbox=inbox, is_finished=is_finished, job_status=job_status)
        )
        (state,) = collect_inbox_state(conversations, set(), set(), scores).values()
        assert state.in_flight == 2  # the task and the running score
        assert [(item["kind"], item["status"]) for item in state.items] == [("score_end", "error")]
        status["score-err"] = "finished"
        status["score-run"] = "finished"
        flag.touch()
        await _ended(runtime, handle)
        (state,) = collect_inbox_state(conversations, set(), set(), scores).values()
        assert state.in_flight == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_explicit_gather_keeps_later_wave_separate(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime], background: bool
) -> None:
    tasks = _Tasks() if background else None
    first, second, later = tmp_path / "a", tmp_path / "b", tmp_path / "later"
    async with _client(tasks) as client, asyncio.timeout(20):
        batch = await _start_batch(client, tmp_path, first, second)
        runtime = runtimes[0]
        call = asyncio.create_task(client.call_tool("wait", {"ids": batch, "gather": True}))
        await _until_value(lambda: True if runtime.active_waits else None)
        extra = await _start(client, tmp_path, later)
        first.touch()
        second.touch()
        reply = await call
        if tasks is not None:
            got = (await _completed(client, tasks.created[-1]["taskId"]))["result"][
                "structuredContent"
            ]
        else:
            got = _data(reply)
        assert got["all_finished"] and {u["invocation_id"] for u in got["updates"]} == set(batch)
        remaining = _data(await client.call_tool("wait", {"wait_seconds": 0}))
        assert remaining["pending_ids"] == [extra]
        later.touch()
        assert (await runtime.manager.wait(extra)) is not None
        final = _data(await client.call_tool("wait", {"wait_seconds": 0}))
        assert final["all_finished"] and [u["invocation_id"] for u in final["updates"]] == [extra]


@pytest.mark.asyncio
async def test_explicit_gather_continues_only_pending_ids(tmp_path: Path) -> None:
    async with _client(_Tasks()) as client:
        first, second = tmp_path / "first", tmp_path / "second"
        batch = await _start_batch(client, tmp_path, first, second)
        result = _data(
            await client.call_tool(
                "wait", {"ids": batch, "gather": True, "wait_seconds": 0, "seq": 1}
            )
        )
        assert "wait(ids=pending_ids, gather=true)" in result["next"]
        assert "omit ids" not in result["next"] and "seq=2" in result["next"]
        first.touch()
        second.touch()


@pytest.mark.asyncio
async def test_wait_three_layer_ordering_and_conflict_cap_protect_body_and_actions(
    runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Client(mcp):
        ctx = cast(
            Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=runtimes[0]))
        )

        def _no_write(*_args: object) -> None:
            return None

        monkeypatch.setattr(wait_delivery, "_write", _no_write)

        # Case 1: 70 file_conflicts + 200 task_changed_files + long body + error + prompt.
        # Layer 1 (error/prompts/follow_up) and Layer 2 (attachment_path/total_chars/conclusion)
        # MUST stay on page 1; file_conflicts is capped at 5 with total=70 and never paged.
        many_conflicts = [
            {"path": f"src/module_{i:03d}.py", "invocation_ids": ["inv-a", "inv-b"]}
            for i in range(70)
        ]
        many_changed = [f"pkg/sub/file_{i:03d}.py" for i in range(200)]
        summary = "核心评审结论：主链路通过，仅一处边界需补测。"
        body = f"## 结论\n{summary}\n\n## 细节\n" + ("正文" * 3000)
        prompt_payload = {
            "prompt_id": "p-1",
            "kind": "question",
            "tool_name": "AskUserQuestion",
            "questions": [{"question": "需要确认方案 A 还是 B？"}],
        }
        payload = cast(
            WaitPayload,
            {
                "reason": "ready",
                "pending_ids": ["inv-run"],
                "all_finished": False,
                "updates": [
                    {
                        "invocation_id": "inv-review",
                        "status": "succeeded",
                        "reason": "finished",
                        "message_id": "conv1:t:review",
                        "output": body,
                        "isolation": {
                            "id": "wt-review",
                            "path": "/tmp/wt-review",
                            "branch": "agentnave/wt-review",
                            "summary_status": "complete",
                            "task_changed_files": many_changed,
                        },
                    },
                    {
                        "invocation_id": "inv-run",
                        "status": "running",
                        "reason": "prompt_pending",
                        "error": {"code": "stall_warn", "message": "waiting on decision"},
                        "prompts": [prompt_payload],
                    },
                ],
                "rounds": [],
                "file_conflicts": many_conflicts,
            },
        )
        budget_wait(payload, wait_delivery.WaitDelivery("card"), None, ctx)
        assert len(compact_json(without_empty_fields(payload)).encode("utf-8")) <= 8000
        review_row = payload["updates"][0]
        run_row = payload["updates"][1]
        # Layer 1 preserved on page 1.
        assert run_row.get("error") == {"code": "stall_warn", "message": "waiting on decision"}
        assert run_row.get("prompts") == [prompt_payload]
        # Layer 2 (attachment_path, total_chars, conclusion) preserved on page 1.
        assert Path(str(review_row.get("attachment_path", ""))).name == "t-review.md"
        assert review_row.get("total_chars") == len(body)
        assert review_row.get("conclusion") == summary
        # file_conflicts capped at 5 + total=70, and never placed into cursor overflow.
        conflicts_shown = payload.get("file_conflicts")
        assert isinstance(conflicts_shown, list) and len(conflicts_shown) <= 5
        assert payload.get("file_conflicts_total") == 70
        if "cursor" in payload:
            # Verify no file_conflicts leaked into overflow pages.
            owner = f"wait:{runtimes[0].conversations.boss_key_of(None) or ''}"
            items, _ = runtimes[0].transport_snapshots.page(owner, payload["cursor"])
            assert all("file_conflicts" not in item for item in items)

        # Case 2: >5 file_conflicts alone with short body -> array of 5 + total, NO cursor!
        short_payload = cast(
            WaitPayload,
            {
                "reason": "ready",
                "pending_ids": [],
                "all_finished": True,
                "updates": [
                    {
                        "invocation_id": "inv-short",
                        "status": "succeeded",
                        "reason": "finished",
                        "message_id": "conv2:t:short",
                        "output": "简短正文，直接内联。",
                    }
                ],
                "rounds": [],
                "file_conflicts": many_conflicts[:12],
            },
        )
        budget_wait(short_payload, DEFAULT_WAIT_DELIVERY, None, ctx)
        assert len(compact_json(without_empty_fields(short_payload)).encode("utf-8")) <= 8000
        assert short_payload["updates"][0].get("output") == "简短正文，直接内联。"
        assert short_payload.get("file_conflicts") == many_conflicts[:5]
        assert short_payload.get("file_conflicts_total") == 12
        assert "cursor" not in short_payload

        # Case 3: Short output + huge task_changed_files -> inline output stays on page 1!
        inline_vs_files = cast(
            WaitPayload,
            {
                "reason": "ready",
                "pending_ids": [],
                "all_finished": True,
                "updates": [
                    {
                        "invocation_id": "inv-inline",
                        "status": "succeeded",
                        "reason": "finished",
                        "message_id": "conv3:t:inline",
                        "output": "内联正文" * 400,
                        "isolation": {
                            "id": "wt-big",
                            "path": "/tmp/wt-big",
                            "branch": "agentnave/wt-big",
                            "summary_status": "complete",
                            "task_changed_files": many_changed,
                        },
                    }
                ],
                "rounds": [],
            },
        )
        budget_wait(inline_vs_files, DEFAULT_WAIT_DELIVERY, None, ctx)
        assert len(compact_json(without_empty_fields(inline_vs_files)).encode("utf-8")) <= 8000
        assert inline_vs_files["updates"][0].get("output") == "内联正文" * 400

        # Case 4 (D1): If Layer 1 leaves no room for even file_conflicts_total, budget_wait rolls
        # back the dedup mark for ALL conflicts (including items 6..10), not only the capped 5.
        from agentnave.transport.artifacts import FileConflict

        dedup = runtimes[0].conversations.file_conflict_dedup
        scope = ("ws-tight", "/repo-tight")
        ten_conflicts: list[FileConflict] = [
            {"path": f"src/module_{i:03d}.py", "invocation_ids": ["inv-a", "inv-b"]}
            for i in range(10)
        ]
        probe = {
            "notice": wait_delivery.REPORT_NOTICE,
            "reason": "ready",
            "pending_ids": [],
            "all_finished": False,
            "updates": [
                {
                    "invocation_id": "inv-tight",
                    "status": "running",
                    "reason": "execution_blocked",
                    "error": {"code": "err", "message": "x"},
                }
            ],
            "rounds": [],
            "cursor": "0" * 32,
            "cursor_lifetime": "process",
        }
        pad = 8000 - len(compact_json(without_empty_fields(probe)).encode("utf-8")) - 10
        tight_payload = cast(
            WaitPayload,
            {
                "reason": "ready",
                "pending_ids": [],
                "all_finished": False,
                "updates": [
                    {
                        "invocation_id": "inv-tight",
                        "status": "running",
                        "reason": "execution_blocked",
                        "error": {"code": "err", "message": "x" * (pad + 1)},
                    }
                ],
                "rounds": [],
            },
        )
        emitted = dedup.filter_new({scope}, {scope: ten_conflicts}, receipt_id=id(tight_payload))
        tight_payload["file_conflicts_total"] = len(emitted)
        tight_payload["file_conflicts"] = emitted[:5]
        budget_wait(tight_payload, DEFAULT_WAIT_DELIVERY, None, ctx)
        assert "file_conflicts" not in tight_payload and "file_conflicts_total" not in tight_payload
        # Next check with only items 6..10 still reports them because rollback restored full state.
        rechecked = dedup.filter_new({scope}, {scope: ten_conflicts[5:]})
        assert rechecked == ten_conflicts[5:]


@pytest.mark.asyncio
async def test_wait_file_conflicts_deduplicated_and_retriggered_on_new_overlap(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    import subprocess

    repo = tmp_path / "conflict-repo"
    repo.mkdir()
    git = [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=t@example.com",
    ]
    subprocess.run([*git, "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        [*git, "commit", "--allow-empty", "-m", "base"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    gate_a = tmp_path / "gate_a"
    gate_b = tmp_path / "gate_b"
    async with Client(mcp) as client:
        a = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "role": "check",
                            "provider": "claude",
                            "prompt": f"WAIT:{gate_a}",
                            "access": "write",
                            "isolation": {},
                        }
                    ],
                    "cwd": str(repo),
                    "manager_session_id": "dedup-boss",
                },
            )
        )
        b = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "role": "check",
                            "provider": "claude",
                            "prompt": f"WAIT:{gate_b}",
                            "access": "write",
                            "isolation": {},
                        }
                    ],
                    "cwd": str(repo),
                    "manager_session_id": "dedup-boss",
                },
            )
        )
        wt_a = Path(a["isolation"]["path"])
        wt_b = Path(b["isolation"]["path"])
        ids = sorted([str(a["invocation_id"]), str(b["invocation_id"])])
        try:
            (wt_a / "first.py").write_text("a\n", encoding="utf-8")
            (wt_b / "first.py").write_text("b\n", encoding="utf-8")

            from agentnave.transport.artifacts import FileConflictDedup, wait_conflicts

            team = FileConflictDedup()
            conversations = runtimes[0].conversations
            assert await wait_conflicts(conversations, set(ids), team=team) == [
                {"path": "first.py", "invocation_ids": ids}
            ]
            assert not await wait_conflicts(conversations, set(ids), team=team)
            # First supervisor wait still sees the initial overlap.
            w1 = _data(
                await client.call_tool(
                    "wait", {"wait_seconds": 0, "manager_session_id": "dedup-boss"}
                )
            )
            assert w1.get("file_conflicts") == [{"path": "first.py", "invocation_ids": ids}]
            assert w1.get("file_conflicts_total") == 1

            # Second wait with identical overlap does NOT repeat file_conflicts.
            w2 = _data(
                await client.call_tool(
                    "wait", {"wait_seconds": 0, "manager_session_id": "dedup-boss"}
                )
            )
            assert "file_conflicts" not in w2 and "file_conflicts_total" not in w2

            # New overlap appears -> reported again!
            (wt_a / "second.py").write_text("a2\n", encoding="utf-8")
            (wt_b / "second.py").write_text("b2\n", encoding="utf-8")
            w3 = _data(
                await client.call_tool(
                    "wait", {"wait_seconds": 0, "manager_session_id": "dedup-boss"}
                )
            )
            assert w3.get("file_conflicts_total") == 2
            assert {item["path"] for item in w3.get("file_conflicts", [])} == {
                "first.py",
                "second.py",
            }

            # Subsequent unchanged wait stays quiet again.
            w4 = _data(
                await client.call_tool(
                    "wait", {"wait_seconds": 0, "manager_session_id": "dedup-boss"}
                )
            )
            assert "file_conflicts" not in w4 and "file_conflicts_total" not in w4
        finally:
            gate_a.touch()
            gate_b.touch()
            await runtimes[0].manager.wait(a["invocation_id"])
            await runtimes[0].manager.wait(b["invocation_id"])


@pytest.mark.asyncio
async def test_codex_mcp_tasks_receipts_carry_exec_hint_gather_batch_pagination_and_seq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    tasks = _Tasks()
    flags = [tmp_path / f"f{i}" for i in range(7)]
    first, second, third, fourth, fifth, sixth, seventh = flags
    try:
        async with _client(tasks) as client:
            # 1. Dispatch (wait=false) on Codex Tasks carries CODEX_TASK_WAIT_NEXT.
            started = _data(
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {"role": "check", "provider": "claude", "prompt": f"WAIT:{first}"},
                            {"role": "check", "provider": "claude", "prompt": f"WAIT:{second}"},
                        ],
                        "cwd": str(tmp_path),
                        "manager_session_id": "codex-tasks-a",
                    },
                )
            )
            assert started["next"] == CODEX_TASK_WAIT_NEXT

            # 2. Inbox wait(seq=1) keeps TASK_ALREADY_WAITING on duplicate wait, and preserves
            #    CODEX_TASK_WAIT_AGAIN + Next wait: seq=2. after Codex 16 KB pagination.
            await client.call_tool("wait", {"seq": 1, "manager_session_id": "codex-tasks-a"})
            task_id = tasks.created[-1]["taskId"]
            refused = _data(await client.call_tool("wait", {"manager_session_id": "codex-tasks-a"}))
            assert refused["reason"] == "already_waiting"
            assert refused["next"] == TASK_ALREADY_WAITING

            long_body = "x" * 20000
            first.write_text(f"RESULT:{long_body}", encoding="utf-8")
            page = (await _completed(client, task_id))["result"]["structuredContent"]
            assert page["reason"] == "ready" and page["seq"] == 1 and page.get("cursor")
            assert str(page["next"]).startswith('wait(cursor="')
            collected = page["updates"][0]["output"]
            while page.get("cursor"):
                page = _data(
                    await client.call_tool(
                        "wait",
                        {"cursor": page["cursor"], "manager_session_id": "codex-tasks-a"},
                    )
                )
                collected += "".join(u.get("output", "") for u in page["updates"])
            assert collected == long_body and page["all_finished"] is False
            assert page["next"] == f"{CODEX_TASK_WAIT_AGAIN_SHORT} Next wait: seq=2."

            # 3. Whole-inbox wait(gather=true, seq=2) keeps GATHER_NOTE_SHORT + Next wait: seq=3.
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "provider": "claude", "prompt": f"WAIT:{third}"}],
                    "cwd": str(tmp_path),
                    "manager_session_id": "codex-tasks-a",
                },
            )
            await client.call_tool(
                "wait", {"gather": True, "seq": 2, "manager_session_id": "codex-tasks-a"}
            )
            gather_task_id = tasks.created[-1]["taskId"]
            third.write_text("FAIL")
            gather_done = (await _completed(client, gather_task_id))["result"]["structuredContent"]
            assert gather_done["all_finished"] is False
            assert (
                gather_done["next"]
                == f"{CODEX_TASK_WAIT_AGAIN_SHORT} {GATHER_NOTE_SHORT} Next wait: seq=3."
            )

            # 4. start_agent(wait=true) early failure on a fresh session (no prior full guidance)
            #    delivers full CODEX_TASK_WAIT_AGAIN + GATHER_NOTE.
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{fourth}"},
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{fifth}"},
                    ],
                    "cwd": str(tmp_path),
                    "wait": True,
                    "manager_session_id": "codex-tasks-b",
                },
            )
            batch_task_id = tasks.created[-1]["taskId"]
            fourth.write_text("FAIL")
            batch_done = (await _completed(client, batch_task_id))["result"]["structuredContent"]
            assert batch_done["next"] == f"{CODEX_TASK_WAIT_AGAIN} {GATHER_NOTE}"

            # 5. Explicit batch wait(ids=[...], gather=true, seq=3) after start_agent(wait=false)
            #    uses the short anchor, keeps batch prefix, omits "ids/", retains the anti-poll
            #    anchor, and appends Next wait: seq=4.
            batch_ids = await _start_batch(client, tmp_path, sixth, seventh)
            await client.call_tool("wait", {"ids": batch_ids, "gather": True, "seq": 3})
            explicit_task_id = tasks.created[-1]["taskId"]
            sixth.write_text("FAIL")
            explicit_done = (await _completed(client, explicit_task_id))["result"][
                "structuredContent"
            ]
            expected_explicit = (
                "Continue this batch with wait(ids=pending_ids, gather=true). "
                + CODEX_TASK_WAIT_AGAIN_SHORT.replace("omit ids/wait_seconds", "omit wait_seconds")
                + " Next wait: seq=4."
            )
            assert explicit_done["next"] == expected_explicit
            assert "omit ids/wait_seconds" not in explicit_done["next"]
            assert "omit wait_seconds" in explicit_done["next"]
            assert "yield_time_ms=300000" in explicit_done["next"]
    finally:
        for flag in flags:
            if not flag.exists():
                flag.touch()


@pytest.mark.asyncio
async def test_mcp_tasks_probe_wait_discarded_does_not_mark_full_guidance_sent(
    tmp_path: Path,
) -> None:
    """A wait_elapsed probe_wait discarded in favour of a WaitTask must not mark full guidance
    as sent, so the session's first delivered `next` is still full and the second is short."""
    tasks = _Tasks()
    first, second = tmp_path / "p1", tmp_path / "p2"
    try:
        async with _client(tasks) as client:
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{first}"},
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{second}"},
                    ],
                    "cwd": str(tmp_path),
                    "wait": True,
                    "manager_session_id": "probe-fresh",
                },
            )
            batch_task_id = tasks.created[-1]["taskId"]
            # Issue a second wait whose probe_wait returns wait_elapsed and is discarded to create
            # a WaitTask; this must NOT mark full guidance as sent for "probe-fresh".
            await client.call_tool("wait", {"manager_session_id": "probe-fresh", "seq": 1})
            extra_task_id = tasks.created[-1]["taskId"]
            await _raw(client, "tasks/cancel", {"taskId": extra_task_id})

            first.write_text("FAIL")
            done = (await _completed(client, batch_task_id))["result"]["structuredContent"]
            # First actually delivered `next` for "probe-fresh" must be the FULL guidance.
            assert done["next"] == f"{TASK_WAIT_AGAIN} {GATHER_NOTE}"

            # A subsequent wait in the same session now receives the short anchor.
            w2 = _data(
                await client.call_tool(
                    "wait", {"wait_seconds": 0, "seq": 2, "manager_session_id": "probe-fresh"}
                )
            )
            assert w2["next"] == f"{TASK_WAIT_AGAIN_SHORT} Next wait: seq=3."
    finally:
        for flag in (first, second):
            if not flag.exists():
                flag.touch()


@pytest.mark.asyncio
async def test_expired_wait_task_guidance_preserves_scope_and_gather_across_paths(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Expired WaitTasks must advise keeping original scope/gather/manager_session_id so
    explicit-ids callers do not steal unrelated waves, while inbox and unreceived
    start_agent(wait=true) callers still omit ids."""
    monkeypatch.setattr(mcp_wait_tasks, "LEASE_SECONDS", 0.05)
    monkeypatch.setattr(mcp_wait_tasks, "ORPHAN_SECONDS", 0.05)
    monkeypatch.setattr(mcp_wait_tasks, "_TICK_SECONDS", 0.02)
    tasks = _Tasks()
    w1a, w1b, w2, inbox_flag, dispatch_flag = (
        tmp_path / "exp_w1a",
        tmp_path / "exp_w1b",
        tmp_path / "exp_w2",
        tmp_path / "exp_inbox",
        tmp_path / "exp_dispatch",
    )
    all_flags = (w1a, w1b, w2, inbox_flag, dispatch_flag)
    try:
        async with _client(tasks) as client, asyncio.timeout(20):
            runtime = runtimes[-1]
            # 1. Explicit ids + gather=true wait expires while an unrelated wave finishes.
            started_w1 = _data(
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {"role": "check", "provider": "claude", "prompt": f"WAIT:{w1a}"},
                            {"role": "check", "provider": "claude", "prompt": f"WAIT:{w1b}"},
                        ],
                        "cwd": str(tmp_path),
                        "manager_session_id": "exp-explicit",
                    },
                )
            )
            batch1 = [item["invocation_id"] for item in started_w1["results"]]
            started_w2 = _data(
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [{"role": "check", "provider": "claude", "prompt": f"WAIT:{w2}"}],
                        "cwd": str(tmp_path),
                        "manager_session_id": "exp-explicit",
                    },
                )
            )
            wave2 = started_w2["invocation_id"]
            await client.call_tool(
                "wait", {"ids": batch1, "gather": True, "manager_session_id": "exp-explicit"}
            )
            explicit_tid = tasks.created[-1]["taskId"]
            w2.touch()
            await _ended(runtime, wave2)
            await _until_value(
                lambda: True if explicit_tid not in runtime.wait_tasks._tasks else None  # pyright: ignore[reportPrivateUsage]
            )
            with pytest.raises(MCPError) as exc_info:
                await _raw(client, "tasks/get", {"taskId": explicit_tid})
            assert exc_info.value.code == -32602
            msg = exc_info.value.error.message
            assert "Call wait again" in msg
            assert "(omit ids," not in msg
            assert "keep the original ids if specified" in msg
            assert "gather" in msg
            assert "omit ids" in msg
            assert "start_agent(wait=true)" in msg

            # Retrying with the original ids + gather collects only batch1; wave2 stays in inbox.
            w1a.touch()
            w1b.touch()
            await _ended(runtime, batch1[0])
            await _ended(runtime, batch1[1])
            retry_batch = _data(
                await client.call_tool(
                    "wait",
                    {
                        "ids": batch1,
                        "gather": True,
                        "manager_session_id": "exp-explicit",
                        "wait_seconds": 0,
                    },
                )
            )
            assert retry_batch["all_finished"] is True
            assert {u["invocation_id"] for u in retry_batch["updates"]} == set(batch1)
            inbox_left = _data(
                await client.call_tool(
                    "wait", {"manager_session_id": "exp-explicit", "wait_seconds": 0}
                )
            )
            assert [u["invocation_id"] for u in inbox_left["updates"]] == [wave2]

            # 2. Inbox wait task expires: retrying with omitted ids collects the inbox item.
            inbox_id = _data(
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {"role": "check", "provider": "claude", "prompt": f"WAIT:{inbox_flag}"}
                        ],
                        "cwd": str(tmp_path),
                        "manager_session_id": "exp-inbox",
                    },
                )
            )["invocation_id"]
            await client.call_tool("wait", {"manager_session_id": "exp-inbox"})
            inbox_tid = tasks.created[-1]["taskId"]
            await _until_value(
                lambda: True if inbox_tid not in runtime.wait_tasks._tasks else None  # pyright: ignore[reportPrivateUsage]
            )
            with pytest.raises(MCPError) as inbox_err:
                await _raw(client, "tasks/get", {"taskId": inbox_tid})
            assert inbox_err.value.code == -32602
            inbox_flag.touch()
            await _ended(runtime, inbox_id)
            inbox_recovered = _data(
                await client.call_tool(
                    "wait", {"manager_session_id": "exp-inbox", "wait_seconds": 0}
                )
            )
            assert [u["invocation_id"] for u in inbox_recovered["updates"]] == [inbox_id]

            # 3. Unreceived start_agent(wait=true) task expires (boss never got ids): omitting ids
            #    with the same manager_session_id still recovers the result.
            before_ids = {item.invocation_id for item in runtime.manager.list_invocations()}
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {"role": "check", "provider": "claude", "prompt": f"WAIT:{dispatch_flag}"}
                    ],
                    "cwd": str(tmp_path),
                    "wait": True,
                    "manager_session_id": "exp-dispatch",
                },
            )
            dispatch_tid = tasks.created[-1]["taskId"]
            (dispatch_id,) = {
                item.invocation_id for item in runtime.manager.list_invocations()
            } - before_ids
            await _until_value(
                lambda: True if dispatch_tid not in runtime.wait_tasks._tasks else None  # pyright: ignore[reportPrivateUsage]
            )
            with pytest.raises(MCPError) as dispatch_err:
                await _raw(client, "tasks/get", {"taskId": dispatch_tid})
            assert dispatch_err.value.code == -32602
            dispatch_flag.touch()
            await _ended(runtime, dispatch_id)
            dispatch_recovered = _data(
                await client.call_tool(
                    "wait", {"manager_session_id": "exp-dispatch", "wait_seconds": 0}
                )
            )
            assert [u["invocation_id"] for u in dispatch_recovered["updates"]] == [dispatch_id]
    finally:
        for flag in all_flags:
            if not flag.exists():
                flag.touch()


@pytest.mark.asyncio
async def test_worker_ask_pending_first_full_wait_again_includes_worker_ask_pending(
    tmp_path: Path, runtimes: list[mcp_runtime.Runtime]
) -> None:
    """When start_agent(wait=true) returns early on worker_ask_pending, its first full `next`
    guidance must include worker_ask_pending alongside prompt_pending and review_needed."""
    from agentnave.core import WorkerAskNotice

    tasks = _Tasks()
    flag = tmp_path / "ask_done"
    try:
        async with _client(tasks) as client, asyncio.timeout(20):
            runtime = runtimes[-1]
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "role": "check",
                            "provider": "claude",
                            "prompt": f"WAIT:{flag}",
                            "enable_worker_channel": True,
                        }
                    ],
                    "cwd": str(tmp_path),
                    "wait": True,
                    "manager_session_id": "ask-full-next",
                },
            )
            tid = tasks.created[-1]["taskId"]
            handle = (runtime.wait_tasks.lookup(tid).arguments.ids or [])[0]
            runtime.conversations.collab.sidecar._bindings[handle].ask_ids.add("ask-1")  # pyright: ignore[reportPrivateUsage]
            runtime.manager.notify_worker_ask(
                handle, WorkerAskNotice("ask-1", "Which mode?", None, "now")
            )
            done = (await _completed(client, tid))["result"]["structuredContent"]
            update = done["wait"]["updates"][0]
            assert update["reason"] == "worker_ask_pending"
            assert update["worker_asks"][0]["ask_id"] == "ask-1"
            assert done["wait"]["all_finished"] is False
            assert done["next"] == f"{TASK_WAIT_AGAIN} {GATHER_NOTE}"
            assert "worker_ask_pending" in done["next"]
    finally:
        if not flag.exists():
            flag.touch()
