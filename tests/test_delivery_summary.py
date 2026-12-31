"""Tests for P1-1 dual-column delivery summary: TokenUsage, diff_shortstat, and compact wait(0) progress."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fake_cli import write_fake_cli
from mcp import Client
from mcp_types import TextContent

from agentnave import mcp_runtime
from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.adapters.base import AdapterHooks
from agentnave.adapters.claude import ClaudeAdapter
from agentnave.adapters.codebuddy import CodeBuddyAdapter
from agentnave.adapters.codex import CodexAdapter
from agentnave.adapters.grok import GrokAdapter
from agentnave.adapters.pi import PiAdapter
from agentnave.core import TASK_SEPARATOR
from agentnave.host import Host
from agentnave.isolated.manager import IsolatedDirs
from agentnave.mcp_server import mcp
from agentnave.models import InvocationStatus, TokenUsage, token_usage


def _installed(_adapter: AdapterHooks) -> bool:
    return True


def _data(reply: Any) -> dict[str, Any]:
    if reply.structured_content is not None:
        return cast(dict[str, Any], reply.structured_content)
    return cast(dict[str, Any], json.loads(cast(TextContent, reply.content[0]).text))


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "app.py").write_text("line1\nline2\nline3\n", encoding="utf-8")
    _git(path, "add", "app.py")
    _git(path, "commit", "-m", "initial")
    return path


# ---------------------------------------------------------------------------
# 1. TokenUsage extraction across mainstream adapters
# ---------------------------------------------------------------------------


def test_token_usage_omits_none_and_rejects_invalid_values() -> None:
    assert token_usage() is None
    assert token_usage(input_tokens=-1, output_tokens=True, cost_usd=float("nan")) is None
    usage = token_usage(input_tokens=120, output_tokens=45, cached_input_tokens=30, cost_usd=0.0125)
    assert usage is not None
    assert usage == TokenUsage(
        input_tokens=120,
        output_tokens=45,
        cached_input_tokens=30,
        cost_usd=0.0125,
    )
    assert usage.to_dict() == {
        "input_tokens": 120,
        "output_tokens": 45,
        "cached_input_tokens": 30,
        "cost_usd": 0.0125,
    }


def test_adapter_usage_extraction_for_codex_claude_codebuddy_grok_pi_and_antigravity() -> None:
    # Codex (turn.completed.usage, including codex_app_server fields)
    codex_stdout = "\n".join(
        [
            json.dumps({"type": "thread.started", "thread_id": "t-1"}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "done", "phase": "final_answer"},
                }
            ),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 1000,
                        "cached_input_tokens": 400,
                        "output_tokens": 250,
                        "reasoning_output_tokens": 80,
                    },
                }
            ),
        ]
    ).encode()
    codex_res = CodexAdapter().parse(0, codex_stdout, b"")
    assert codex_res.status is InvocationStatus.SUCCEEDED
    assert codex_res.usage == TokenUsage(
        input_tokens=1000,
        output_tokens=250,
        cached_input_tokens=400,
        reasoning_output_tokens=80,
    )

    # Claude & CodeBuddy (result event with usage + total_cost_usd)
    claude_stdout = (
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "result": "ok",
                "session_id": "c-1",
                "usage": {
                    "input_tokens": 500,
                    "cache_read_input_tokens": 200,
                    "output_tokens": 120,
                },
                "total_cost_usd": 0.042,
            }
        ).encode()
        + b"\n"
    )
    for adapter in (ClaudeAdapter(), CodeBuddyAdapter()):
        res = adapter.parse(0, claude_stdout, b"")
        assert res.status is InvocationStatus.SUCCEEDED
        assert res.usage == TokenUsage(
            input_tokens=500,
            output_tokens=120,
            cached_input_tokens=200,
            cost_usd=0.042,
        )

    # Grok: aggregated modelUsage across models
    grok_model_usage = "\n".join(
        [
            json.dumps({"type": "text", "data": "answer"}),
            json.dumps(
                {
                    "type": "end",
                    "sessionId": "g-1",
                    "stopReason": "end_turn",
                    "modelUsage": {
                        "grok-4": {
                            "inputTokens": 300,
                            "outputTokens": 70,
                            "cacheReadInputTokens": 100,
                            "reasoningTokens": 20,
                            "costUSD": 0.01,
                        },
                        "grok-4-fast": {
                            "inputTokens": 150,
                            "outputTokens": 30,
                            "costUSD": 0.005,
                        },
                    },
                }
            ),
        ]
    ).encode()
    grok_res = GrokAdapter().parse(0, grok_model_usage, b"")
    assert grok_res.usage is not None
    assert grok_res.usage.input_tokens == 450
    assert grok_res.usage.output_tokens == 100
    assert grok_res.usage.cached_input_tokens == 100
    assert grok_res.usage.reasoning_output_tokens == 20
    assert grok_res.usage.cost_usd == pytest.approx(0.015)

    # Grok: top-level usage
    grok_top = "\n".join(
        [
            json.dumps({"type": "text", "data": "answer"}),
            json.dumps(
                {
                    "type": "end",
                    "session_id": "g-2",
                    "usage": {"input_tokens": 90, "output_tokens": 10, "total_tokens": 100},
                }
            ),
        ]
    ).encode()
    grok_top_res = GrokAdapter().parse(0, grok_top, b"")
    assert grok_top_res.usage == TokenUsage(input_tokens=90, output_tokens=10, total_tokens=100)

    # Pi: assistant message_end usage
    pi_stdout = "\n".join(
        [
            json.dumps({"type": "session", "id": "p-1"}),
            json.dumps(
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "pi reply"}],
                        "stopReason": "stop",
                        "usage": {
                            "input": 210,
                            "output": 40,
                            "cacheRead": 50,
                            "totalTokens": 300,
                            "cost": {"total": 0.002},
                        },
                    },
                }
            ),
            json.dumps({"type": "agent_end"}),
        ]
    ).encode()
    pi_res = PiAdapter().parse(0, pi_stdout, b"")
    assert pi_res.usage == TokenUsage(
        input_tokens=210,
        output_tokens=40,
        cached_input_tokens=50,
        total_tokens=300,
        cost_usd=0.002,
    )

    # Antigravity: real token usage extracted; missing/context-only usage stays None
    agy_with_usage = (
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "a-1",
                    "status": "SUCCESS",
                    "response": "ok",
                    "usage": {"input_tokens": 120, "output_tokens": 30},
                },
            }
        ).encode()
        + b"\n"
    )
    agy_without_usage = (
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "a-2",
                    "status": "SUCCESS",
                    "response": "ok",
                    "usage": {"used": 4096, "size": 128000},
                },
            }
        ).encode()
        + b"\n"
    )
    assert AntigravityAdapter().parse(0, agy_with_usage, b"").usage == TokenUsage(
        input_tokens=120, output_tokens=30
    )
    assert AntigravityAdapter().parse(0, agy_without_usage, b"").usage is None

    # No usage reported -> stays None
    no_usage_claude = (
        json.dumps(
            {"type": "result", "subtype": "success", "result": "ok", "session_id": "c-2"}
        ).encode()
        + b"\n"
    )
    assert ClaudeAdapter().parse(0, no_usage_claude, b"").usage is None


# ---------------------------------------------------------------------------
# 2. Isolated directory diff_shortstat (committed, uncommitted, untracked, 0 changes)
# ---------------------------------------------------------------------------


def test_isolated_summary_diff_shortstat_cases(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    isolated = IsolatedDirs(tmp_path / "data")

    # Case A: 0 changes -> diff_shortstat omitted (None)
    wt_clean = isolated.create(repo, workspace_id="ws-clean")
    summary_clean = isolated.summarize_changes(wt_clean.id)
    assert summary_clean.summary_status == "complete"
    assert summary_clean.diff_shortstat is None
    assert summary_clean.task_changed_files == ()

    # Case B: committed change -> standard git diff --shortstat
    wt_commit = isolated.create(repo, workspace_id="ws-commit")
    wt_commit_path = Path(wt_commit.worktree_path)
    (wt_commit_path / "app.py").write_text("line1\nchanged\nline3\nadded\n", encoding="utf-8")
    _git(wt_commit_path, "add", "app.py")
    _git(wt_commit_path, "commit", "-m", "update app")
    summary_commit = isolated.summarize_changes(wt_commit.id)
    assert summary_commit.diff_shortstat is not None
    assert "1 file changed" in summary_commit.diff_shortstat
    assert "2 insertions(+)" in summary_commit.diff_shortstat
    assert "1 deletion(-)" in summary_commit.diff_shortstat
    assert summary_commit.uncommitted is False

    # Case C: uncommitted tracked edit + untracked file
    (wt_commit_path / "app.py").write_text(
        "line1\nchanged\nline3\nadded\nextra\n", encoding="utf-8"
    )
    (wt_commit_path / "new_file.txt").write_text("hello\n", encoding="utf-8")
    summary_dirty = isolated.summarize_changes(wt_commit.id)
    assert summary_dirty.diff_shortstat is not None
    assert "1 file changed" in summary_dirty.diff_shortstat
    assert "3 insertions(+)" in summary_dirty.diff_shortstat
    assert "1 untracked" in summary_dirty.diff_shortstat
    assert summary_dirty.uncommitted is True


# ---------------------------------------------------------------------------
# 3. End-to-end MCP delivery: usage, diff_shortstat, dual-column facts, and compact wait(0)
# ---------------------------------------------------------------------------


@pytest.fixture
def mcp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    yield bin_dir


@pytest.mark.asyncio
async def test_wait_and_artifacts_expose_usage_diff_shortstat_and_observed_facts(
    tmp_path: Path, mcp_env: Path
) -> None:
    repo = _init_repo(tmp_path / "repo")
    write_fake_cli(
        mcp_env,
        "claude",
        "import json, pathlib, subprocess, sys\n"
        f"prompt = sys.stdin.read().split({TASK_SEPARATOR!r}, 1)[0].strip()\n"
        "cwd = pathlib.Path.cwd()\n"
        "if prompt == 'EDIT_COMMIT':\n"
        "    (cwd / 'app.py').write_text('line1\\nupdated\\nline3\\n', encoding='utf-8')\n"
        "    subprocess.run(['git', 'add', 'app.py'], cwd=cwd, check=True)\n"
        "    subprocess.run(['git', 'commit', '-m', 'edit'], cwd=cwd, check=True)\n"
        "    reply = '## 交付头\\n- **结论**：Updated app.py\\n- **产物**：`app.py`\\n'\n"
        "    usage = {'input_tokens': 320, 'cache_read_input_tokens': 100, 'output_tokens': 80}\n"
        "    cost = 0.012\n"
        "elif prompt == 'CLAIM_BUT_NO_EDIT':\n"
        "    reply = '## 交付头\\n- **结论**：Claimed edit\\n- **产物**：`app.py`\\n'\n"
        "    usage = None\n"
        "    cost = None\n"
        "else:\n"
        "    reply = 'plain ok'\n"
        "    usage = None\n"
        "    cost = None\n"
        "event = {'type': 'result', 'subtype': 'success', 'result': reply, 'session_id': 's-' + prompt}\n"
        "if usage is not None:\n"
        "    event['usage'] = usage\n"
        "    event['total_cost_usd'] = cost\n"
        "print(json.dumps(event))\n",
    )

    async with Client(mcp) as client:
        # Task 1: isolated write task with real edit + usage
        started = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "role": "edit",
                            "provider": "claude",
                            "prompt": "EDIT_COMMIT",
                            "access": "write",
                            "isolation": {},
                        }
                    ],
                    "cwd": str(repo),
                    "manager_session_id": "boss-1",
                },
            )
        )
        inv1 = started["invocation_id"]
        conv1 = started["conversation_id"]
        waited1 = _data(
            await client.call_tool("wait", {"ids": [inv1], "manager_session_id": "boss-1"})
        )
        update1 = waited1["updates"][0]
        assert update1["usage"] == {
            "input_tokens": 320,
            "output_tokens": 80,
            "cached_input_tokens": 100,
            "cost_usd": 0.012,
        }
        facts1 = update1["facts"]
        assert facts1["status"] == "succeeded"
        assert facts1["usage"] == update1["usage"]
        assert "1 file changed" in facts1["diff_shortstat"]
        assert facts1["changed_file_count"] == 1
        assert "uncommitted_changes" not in facts1

        # Re-read with detail="card" and detail="outline" to verify dual-column separation
        for detail in ("card", "outline"):
            view = _data(
                await client.call_tool(
                    "wait",
                    {
                        "ids": [inv1],
                        "wait_seconds": 0,
                        "detail": detail,
                        "manager_session_id": "boss-1",
                    },
                )
            )
            row = view["updates"][0]
            assert "output" not in row
            assert row["facts"]["diff_shortstat"] == facts1["diff_shortstat"]
            assert row["facts"]["usage"] == update1["usage"]
            assert row["isolation"]["diff_shortstat"] == facts1["diff_shortstat"]
            if detail == "card":
                assert "Updated app.py" in row["conclusion"]

        # read_conversation(mode="artifacts") exposes declared artifacts vs isolation diff_shortstat + usage
        ledger = _data(
            await client.call_tool(
                "read_conversation",
                {
                    "conversation_id": conv1,
                    "manager_session_id": "boss-1",
                    "mode": "artifacts",
                },
            )
        )
        (artifact_item,) = ledger["items"]
        assert "app.py" in artifact_item["declared"]
        assert "1 file changed" in artifact_item["isolation"]["diff_shortstat"]
        assert artifact_item["usage"] == update1["usage"]

        # Task 2: worker claims edit in self-report, but server observes 0 changes & no usage
        started2 = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [
                        {
                            "role": "noop",
                            "provider": "claude",
                            "prompt": "CLAIM_BUT_NO_EDIT",
                            "access": "write",
                            "isolation": {},
                        }
                    ],
                    "cwd": str(repo),
                    "manager_session_id": "boss-1",
                },
            )
        )
        waited2 = _data(
            await client.call_tool(
                "wait", {"ids": [started2["invocation_id"]], "manager_session_id": "boss-1"}
            )
        )
        update2 = waited2["updates"][0]
        assert "usage" not in update2
        assert update2["facts"]["changed_file_count"] == 0
        assert "diff_shortstat" not in update2["facts"]


@pytest.mark.asyncio
async def test_wait_zero_returns_compact_progress_heads_and_activity(
    tmp_path: Path, mcp_env: Path
) -> None:
    gate = tmp_path / "release"
    write_fake_cli(
        mcp_env,
        "claude",
        "import json, os, sys, time\n"
        f"gate = {str(gate)!r}\n"
        "msgs = [\n"
        "    'step 1   with   spaces\\n\\nline2',\n"
        "    'step 2\\n\\tindented',\n"
        "    'step 3   noisy\\n\\n\\noutput',\n"
        "    'step 4\\n  latest   progress   item',\n"
        "]\n"
        "for idx, text in enumerate(msgs):\n"
        "    print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': text}]}}), flush=True)\n"
        "    if idx == len(msgs) - 1:\n"
        "        print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Bash'}]}}), flush=True)\n"
        "while not os.path.exists(gate):\n"
        "    time.sleep(0.03)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'done', 'session_id': 's-prog'}), flush=True)\n",
    )

    async with Client(mcp) as client:
        started = _data(
            await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "prog", "provider": "claude", "prompt": "run"}],
                    "cwd": str(tmp_path),
                },
            )
        )
        inv = started["invocation_id"]
        peek: dict[str, Any] = {}
        async with asyncio.timeout(5):
            while True:
                res = _data(await client.call_tool("wait", {"ids": [inv], "wait_seconds": 0}))
                peek = res["updates"][0]
                if peek.get("activity", {}).get("tool_name") == "Bash" and peek.get(
                    "progress_heads"
                ):
                    break
                await asyncio.sleep(0.05)

        heads = cast(list[str], peek["progress_heads"])
        assert len(heads) == 2
        assert heads == ["step 3 noisy output", "step 4 latest progress item"]
        assert all("\n" not in h and "  " not in h and len(h) <= 200 for h in heads)
        assert isinstance(peek["progress_age_ms"], int)
        assert peek["activity"]["kind"] == "tool"
        assert peek["activity"]["tool_name"] == "Bash"

        gate.touch()
        done = _data(await client.call_tool("wait", {"ids": [inv]}))
        assert done["updates"][0]["status"] == "succeeded"


# ---------------------------------------------------------------------------
# 4. Regression tests for review findings (P1-1 budget, P1-2 multi-step usage, P2-1/P2-4)
# ---------------------------------------------------------------------------


def test_pi_usage_sums_across_multiple_assistant_turns() -> None:
    events = [
        json.dumps({"type": "session", "id": "p-multi"}),
        *[
            json.dumps(
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": f"step {i}"}],
                        "stopReason": "toolUse" if i < 3 else "stop",
                        "usage": {
                            "input": i * 1000,
                            "output": 10,
                            "cacheRead": 50,
                            "totalTokens": i * 1000 + 10,
                            "cost": {"total": 0.01},
                        },
                    },
                }
            )
            for i in (1, 2, 3)
        ],
        json.dumps({"type": "agent_end"}),
    ]
    res = PiAdapter().parse(0, ("\n".join(events) + "\n").encode(), b"")
    assert res.status is InvocationStatus.SUCCEEDED
    assert res.usage is not None
    assert res.usage.input_tokens == 6000
    assert res.usage.output_tokens == 30
    assert res.usage.cached_input_tokens == 150
    assert res.usage.total_tokens == 6030
    assert res.usage.cost_usd == pytest.approx(0.03)


def test_codex_app_server_turn_usage_accumulates_and_tracks_warm_delta_and_failed_turn() -> None:
    from agentnave.adapters import codex_app_server

    # Multi-step turn with cumulative thread total -> warm turn 2 subtracts turn 1 baseline.
    turn1 = codex_app_server._turn_usage(  # pyright: ignore[reportPrivateUsage]
        latest_total={"input_tokens": 3000, "output_tokens": 120, "cached_input_tokens": 500},
        base_total=None,
    )
    assert turn1 == {"input_tokens": 3000, "output_tokens": 120, "cached_input_tokens": 500}

    turn2 = codex_app_server._turn_usage(  # pyright: ignore[reportPrivateUsage]
        latest_total={"input_tokens": 5200, "output_tokens": 200, "cached_input_tokens": 900},
        base_total=turn1,
    )
    assert turn2 == {"input_tokens": 2200, "output_tokens": 80, "cached_input_tokens": 400}

    # Repeated identical snapshot (e.g. rate-limit re-emission) yields zero delta -> omitted (None).
    assert (
        codex_app_server._turn_usage(  # pyright: ignore[reportPrivateUsage]
            latest_total=turn1,
            base_total=turn1,
        )
        is None
    )

    # Without `total`, do not guess -> None.
    assert (
        codex_app_server._turn_usage(  # pyright: ignore[reportPrivateUsage]
            latest_total=None,
            base_total=None,
        )
        is None
    )

    # Failed turn keeps observed usage and survives codex _capture_line + parse.
    failed_event = codex_app_server.turn_end(
        {"status": "failed", "error": {"message": "tool boom"}},
        {"input_tokens": 420, "output_tokens": 15},
    )
    assert failed_event["type"] == "turn.failed"
    assert failed_event["usage"] == {"input_tokens": 420, "output_tokens": 15}
    parsed = CodexAdapter().parse(1, (json.dumps(failed_event) + "\n").encode(), b"")
    assert parsed.status is InvocationStatus.FAILED
    assert parsed.usage == TokenUsage(input_tokens=420, output_tokens=15)


def test_diff_shortstat_returns_none_when_git_diff_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.isolated import summary as iso_summary
    from agentnave.isolated.repo import GitResult

    def fake_run_git(*_args: object, **_kwargs: object) -> GitResult:
        return GitResult(returncode=128, stdout=b"", stderr="fatal: bad object")

    monkeypatch.setattr(iso_summary, "run_git", fake_run_git)
    # Even when untracked files exist in status_raw, a failed git diff must not report "1 untracked".
    res = iso_summary._diff_shortstat(  # pyright: ignore[reportPrivateUsage]
        tmp_path, "0" * 40, b"? new_file.txt\x00"
    )
    assert res is None


def test_budget_wait_keeps_all_rows_and_paginates_without_metadata_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager
    from agentnave.mcp_payloads import WaitPayload
    from agentnave.mcp_projection import compact_json, without_empty_fields
    from agentnave.transport.packer import Snapshots
    from agentnave.transport.wait_delivery import (
        DEFAULT_WAIT_DELIVERY,
        WaitDelivery,
        budget_wait,
    )

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    manager = InvocationManager()
    conversations = Conversations(manager, tmp_path / "data", host=Host())
    runtime = SimpleNamespace(
        conversations=conversations,
        transport_snapshots=Snapshots(),
    )
    ctx = cast(Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=runtime)))

    long_files = [f"src/deep/module_{i:02d}/" + ("x" * 70) + ".py" for i in range(20)]

    # Case 1: card mode with 6 tasks and 20 long paths each -> all 6 rows stay on page 1.
    card_payload = cast(
        WaitPayload,
        {
            "reason": "ready",
            "pending_ids": [],
            "all_finished": True,
            "updates": [
                {
                    "invocation_id": f"inv-{i}",
                    "status": "succeeded",
                    "elapsed_ms": 120,
                    "output": f"reply-{i}",
                    "usage": {"input_tokens": 100, "output_tokens": 20},
                    "isolation": {
                        "id": f"wt-{i}",
                        "path": f"/tmp/wt-{i}",
                        "branch": f"agentnave/wt-{i}",
                        "summary_status": "complete",
                        "diff_shortstat": "20 files changed, 40 insertions(+)",
                        "task_changed_files": long_files,
                    },
                }
                for i in range(6)
            ],
            "rounds": [],
        },
    )
    budget_wait(card_payload, WaitDelivery(detail="card"), None, ctx)
    assert len(card_payload["updates"]) == 6
    assert len(compact_json(without_empty_fields(card_payload)).encode("utf-8")) <= 8000

    # Case 2: auto mode with huge body + 20 very long paths + huge warning -> paginates without ValueError.
    huge_files = [f"src/very/long/path_{i:02d}/" + ("a" * 300) + ".py" for i in range(20)]
    auto_payload = cast(
        WaitPayload,
        {
            "reason": "ready",
            "pending_ids": [],
            "all_finished": True,
            "updates": [
                {
                    "invocation_id": "inv-big",
                    "status": "succeeded",
                    "elapsed_ms": 500,
                    "output": "正文内容\n" * 1800,
                    "warnings": ["W" * 6800],
                    "usage": {"input_tokens": 500, "output_tokens": 90},
                    "isolation": {
                        "id": "wt-big",
                        "path": "/tmp/wt-big",
                        "branch": "agentnave/wt-big",
                        "summary_status": "complete",
                        "diff_shortstat": "20 files changed, 100 insertions(+)",
                        "task_changed_files": huge_files,
                    },
                }
            ],
            "rounds": [],
        },
    )
    budget_wait(auto_payload, DEFAULT_WAIT_DELIVERY, None, ctx)
    assert len(compact_json(without_empty_fields(auto_payload)).encode("utf-8")) <= 8000


def test_codex_cold_resume_does_not_recount_prior_thread_usage_and_establishes_warm_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentnave.adapters import codex as codex_mod
    from agentnave.adapters import codex_app_server

    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(codex_app_server, "emit", emitted.append)

    class FakeConnection:
        def __init__(self, notifications: list[dict[str, Any]]) -> None:
            self._notifications = list(notifications)
            self._turn_seq = 0

        def request(self, method: str, _params: dict[str, Any]) -> dict[str, Any]:
            if method == "thread/resume":
                return {"thread": {"id": "thr-resumed"}, "model": "gpt-5.4"}
            if method == "turn/start":
                self._turn_seq += 1
                return {"turn": {"id": f"turn-{self._turn_seq}"}}
            raise AssertionError(f"unexpected request {method}")

        def notification(self) -> dict[str, Any]:
            return self._notifications.pop(0)

    class FakeInputs:
        def set_target(self, _conn: object, _tid: str, _turn_id: str) -> None:
            pass

    # Prior thread had 3000 input tokens before cold resume.
    # Turn 1 after cold resume: has no reliable pre-turn baseline (even if rate-limit re-emits
    # the snapshot), so usage is omitted (None) while latest_total (5200) is saved as baseline.
    # Turn 2 in the same warm process: one step (600) + duplicate rate-limit snapshot (still 5800)
    # -> idempotent delta is 600, never double-counted.
    conn = FakeConnection(
        [
            {"method": "turn/started", "params": {"threadId": "thr-resumed", "turnId": "turn-1"}},
            {
                "method": "thread/tokenUsage/updated",
                "params": {
                    "threadId": "thr-resumed",
                    "turnId": "turn-1",
                    "tokenUsage": {
                        "total": {"inputTokens": 3800, "outputTokens": 40},
                        "last": {"inputTokens": 800, "outputTokens": 40},
                    },
                },
            },
            {
                "method": "thread/tokenUsage/updated",
                "params": {
                    "threadId": "thr-resumed",
                    "turnId": "turn-1",
                    "tokenUsage": {
                        "total": {"inputTokens": 5200, "outputTokens": 100},
                        "last": {"inputTokens": 1400, "outputTokens": 60},
                    },
                },
            },
            {
                "method": "item/completed",
                "params": {
                    "threadId": "thr-resumed",
                    "turnId": "turn-1",
                    "item": {"type": "agentMessage", "text": "turn1 ok", "phase": "final_answer"},
                },
            },
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "thr-resumed",
                    "turn": {"id": "turn-1", "status": "completed"},
                },
            },
            {"method": "turn/started", "params": {"threadId": "thr-resumed", "turnId": "turn-2"}},
            {
                "method": "thread/tokenUsage/updated",
                "params": {
                    "threadId": "thr-resumed",
                    "turnId": "turn-2",
                    "tokenUsage": {
                        "total": {"inputTokens": 5800, "outputTokens": 130},
                        "last": {"inputTokens": 600, "outputTokens": 30},
                    },
                },
            },
            {
                "method": "thread/tokenUsage/updated",
                "params": {
                    "threadId": "thr-resumed",
                    "turnId": "turn-2",
                    "tokenUsage": {
                        "total": {"inputTokens": 5800, "outputTokens": 130},
                        "last": {"inputTokens": 600, "outputTokens": 30},
                    },
                },
            },
            {
                "method": "item/completed",
                "params": {
                    "threadId": "thr-resumed",
                    "turnId": "turn-2",
                    "item": {"type": "agentMessage", "text": "turn2 ok", "phase": "final_answer"},
                },
            },
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "thr-resumed",
                    "turn": {"id": "turn-2", "status": "completed"},
                },
            },
        ]
    )

    thread = codex_app_server.resume_thread(
        cast(Any, conn), {"session_id": "thr-resumed", "prompt": "p1", "cwd": "/tmp"}, "auto", None
    )
    assert thread.resumed is True
    end1 = codex_app_server.run_turn(
        cast(Any, conn), thread, {"prompt": "p1", "cwd": "/tmp"}, cast(Any, FakeInputs())
    )
    emitted.append(end1)
    captured1 = b"".join(
        codex_mod._capture_line(json.dumps(ev).encode())  # pyright: ignore[reportPrivateUsage]
        for ev in emitted
    )
    parsed1 = CodexAdapter().parse(0, captured1, b"")
    assert parsed1.status is InvocationStatus.SUCCEEDED
    assert parsed1.usage is None

    emitted.clear()
    end2 = codex_app_server.run_turn(
        cast(Any, conn), thread, {"prompt": "p2", "cwd": "/tmp"}, cast(Any, FakeInputs())
    )
    emitted.append(end2)
    captured2 = b"".join(
        codex_mod._capture_line(json.dumps(ev).encode())  # pyright: ignore[reportPrivateUsage]
        for ev in emitted
    )
    parsed2 = CodexAdapter().parse(0, captured2, b"")
    assert parsed2.status is InvocationStatus.SUCCEEDED
    assert parsed2.usage == TokenUsage(input_tokens=600, output_tokens=30)


def test_observed_facts_omits_changed_file_count_when_truncated() -> None:
    from agentnave.transport.reports import observed_facts

    for flag in ("truncated", "task_changed_files_truncated"):
        facts = observed_facts(
            {
                "status": "succeeded",
                "elapsed_ms": 50,
                "isolation": {
                    "summary_status": "complete",
                    "diff_shortstat": "201 untracked",
                    "task_changed_files": [f"f{i}.txt" for i in range(200)],
                    flag: True,
                },
            }
        )
        assert facts is not None
        assert facts["diff_shortstat"] == "201 untracked"
        assert "changed_file_count" not in facts
