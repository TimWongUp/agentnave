"""Tests for ADR-0161: T3 sub-boss unified recommend_seat, specialist leaf boundaries,
lifecycle cleanup, AGN sub-boss specialist dispatch, and handoff/score guardrails."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from conftest import write_group_seats
from fake_cli import write_fake_cli
from mcp.client import Client

from agentnave import mcp_runtime, t3, t3_recommend
from agentnave.adapters.base import PreparedCommand
from agentnave.adapters.claude import ClaudeAdapter, print_command
from agentnave.core import TASK_SEPARATOR
from agentnave.decision_model import ChoiceAnswer
from agentnave.mcp_server import mcp
from agentnave.models import Host, InvocationRequest
from agentnave.t3_cache import InstanceAvailability, InstanceModels
from agentnave.t3_seats import T3Candidate, T3Seat, T3SeatsFile

pytestmark = pytest.mark.asyncio


def _payload(structured: dict[str, Any] | None) -> dict[str, Any]:
    assert structured is not None
    return cast(dict[str, Any], structured.get("result", structured))


def _t3_seats_doc() -> T3SeatsFile:
    return T3SeatsFile(
        version=1,
        enabled=True,
        bosses=["codex", "claude", "antigravity"],
        seats=[
            T3Seat(
                id="explorer-easy",
                kind="explorer",
                role="Explorer",
                description="Read-only lookup",
                access="read",
                difficulty="easy",
                candidates=[T3Candidate(instance="inst-a", model="m-read")],
            ),
            T3Seat(
                id="worker-easy",
                kind="worker",
                role="Worker",
                description="Code edits",
                access="write",
                difficulty="easy",
                candidates=[T3Candidate(instance="inst-a", model="m-write")],
            ),
            T3Seat(
                id="image-generator",
                kind="image",
                role="Image",
                description="Generate images",
                access="write",
                candidates=[T3Candidate(instance="inst-a", model="m-img")],
            ),
        ],
        review={"correctness-reviewer": [T3Candidate(instance="inst-a", model="m-rev")]},
    )


def _write_t3_env(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    enabled: bool = True,
    picker: str = "boss",
    auto_specialists: bool = True,
    with_bot: bool = True,
) -> Path:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    t3.reset_t3_mode_cache()
    (root / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "split",
                "auto_specialists": auto_specialists,
            }
        ),
        encoding="utf-8",
    )
    (root / "seats.json").write_text(
        json.dumps({"version": 1, "picker": picker, "random_candidates": False}),
        encoding="utf-8",
    )
    doc = _t3_seats_doc().model_copy(update={"enabled": enabled})
    (root / "t3-seats.json").write_text(doc.model_dump_json(), encoding="utf-8")
    bots_root = root / "bots-home"
    if with_bot:
        spec_dir = bots_root / "analyst"
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "PERSONA.md").write_text("You are Analyst.", encoding="utf-8")
        (root / "bots.json").write_text(
            json.dumps(
                {
                    "version": 3,
                    "root": str(bots_root),
                    "bots": [
                        {
                            "id": "analyst",
                            "name": "Analyst",
                            "description": "Data analysis specialist",
                            "provider": "claude",
                            "model": "fake-m",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
    work = root / "work"
    work.mkdir(exist_ok=True)
    return work


_LEAF_FAKE_SCRIPT = r"""
import json, os, sys, time, uuid
from pathlib import Path
from agentnave.collab import worker_cli

first = sys.stdin.readline()
prompt = json.loads(first)["prompt"] if first.startswith('{"prompt"') else first + sys.stdin.read()
task, _, _ = prompt.partition(SEPARATOR)
task = task.strip()
session = "bot-" + uuid.uuid4().hex[:8]

# Verify T3 env vars are stripped and specialist has NO swarm authority.
t3_leaks = [k for k in os.environ if k.upper().startswith("T3CODE_")]
assert not t3_leaks, f"T3CODE_ leaked into specialist: {t3_leaks}"
for action in ("dispatch", "list-seats", "recommend-seat"):
    res = worker_cli.call_channel(
        {"action": action, "prompt": "x", "access": "read", "seat": "worker-easy"},
        timeout=5,
    )
    assert not res.get("ok"), f"specialist unexpectedly allowed {action}: {res}"

if task == "prompt-test":
    print(
        json.dumps(
            {
                "type": "agentnave_prompt",
                "prompt_id": "a" * 32,
                "kind": "question",
                "tool_name": "AskUserQuestion",
                "tool_input": "Pick one",
                "questions": [{"question": "Color?", "options": [{"label": "blue"}]}],
            }
        ),
        flush=True,
    )
    ans = json.loads(sys.stdin.readline())
    assert ans["answers"]["Color?"] == "blue", ans
    reply = "answered-blue"
elif task.startswith("hang:"):
    marker = Path(task.split(":", 1)[1])
    marker.write_text(str(os.getpid()), encoding="utf-8")
    time.sleep(60)
    reply = "never"
else:
    reply = f"leaf-ok:{task}"

print(
    json.dumps(
        {
            "type": "result",
            "result": reply,
            "session_id": session,
            "num_turns": 1,
            "is_error": False,
        }
    ),
    flush=True,
)
"""


def _install_leaf_fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    write_fake_cli(
        bin_dir,
        "claude",
        _LEAF_FAKE_SCRIPT.replace("SEPARATOR", repr(TASK_SEPARATOR)),
    )
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])

    def prepare(self: ClaudeAdapter, request: InvocationRequest) -> PreparedCommand:
        cmd = print_command(self, request)
        if request.prompt.lstrip().startswith("prompt-test"):
            return replace(
                cmd,
                stdin=(json.dumps({"prompt": request.prompt}) + "\n").encode(),
                keep_stdin_open=True,
            )
        return cmd

    monkeypatch.setattr(ClaudeAdapter, "prepare", prepare)


async def test_handoff_waiting_list_and_claim_guardrails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    monkeypatch.delenv("T3CODE_THREAD_ID", raising=False)
    t3.reset_t3_mode_cache()
    work = tmp_path / "repo"
    work.mkdir()

    async with Client(mcp) as client:
        empty = _payload((await client.call_tool("handoff", {})).structured_content)
        assert empty["waiting"] == []
        assert "agn-handoff" in empty["next"]

        released = _payload(
            (
                await client.call_tool(
                    "handoff",
                    {
                        "release": True,
                        "title": "Handoff Demo",
                        "cwd": str(work),
                        "note": "Progress note",
                        "manager_session_id": "boss-old",
                    },
                )
            ).structured_content
        )
        ws_id = released["workspace_id"]

        waiting = _payload((await client.call_tool("handoff", {})).structured_content)
        assert len(waiting["waiting"]) == 1
        assert "agn-handoff" in waiting["next"]
        assert "multiple candidates" in waiting["next"]
        assert "cwd" in waiting["next"]

        claimed = _payload(
            (
                await client.call_tool(
                    "handoff",
                    {"workspace_id": ws_id, "manager_session_id": "boss-new"},
                )
            ).structured_content
        )
        assert claimed["status"] == "claimed"
        assert "in_use=true" in claimed["next"]


async def test_t3_child_can_call_selected_catalog_from_an_unselected_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_t3_env(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("pi", "env", "pi"))
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        main_tools = (await client.list_tools(cache_mode="refresh")).tools
        assert mcp_runtime.t3_active_mode() is None
        assert (await client.call_tool("recommend_seat", {})).is_error
        monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:pi")
        t3.reset_t3_mode_cache()
        assert (await client.list_tools(cache_mode="refresh")).tools == main_tools
        assert mcp_runtime.t3_active_mode() is None
        response = await client.call_tool("recommend_seat", {})
        assert not response.is_error, response.content
        seat_ids = {
            sid
            for group in _payload(response.structured_content)["seats"]
            for sid in (
                group.get("seats", {}).values() if "seats" in group else [group.get("seat")]
            )
        }
        assert "worker-easy" in seat_ids
        listed = await client.call_tool("list_members", {})
        assert "task" in _payload(listed.structured_content)["restricted"]
        # T3 threads answer list_members themselves; a user picking a model sees every one there too.
        listing = [{"id": "opus", "label": "Opus 5.6"}, {"id": "claude-opus-5-5"}]
        (tmp_path / "cli-defaults.json").write_text(
            json.dumps({"version": 1, "clis": {"claude": {"models": listing}}})
        )
        expanded = await client.call_tool("list_members", {"provider": "claude"})
        details = _payload(_payload(expanded.structured_content)["provider_details"])
        assert details["selectable_models"] == {
            "opus": "Opus 5.6",
            "claude-opus-5-5": "claude-opus-5-5",
        }
        for preset, allowed in (("meetings", False), ("off", True)):
            (tmp_path / "orchestration.json").write_text(
                json.dumps({"version": 1, "preset": preset})
            )
            result = await client.call_tool("recommend_seat", {})
            assert result.is_error is not allowed
        # A followed account can be the only active parent, even with the child CLI off.
        followed = _t3_seats_doc().model_copy(update={"bosses": None})
        (tmp_path / "t3-seats.json").write_text(followed.model_dump_json())
        (tmp_path / "orchestration.json").write_text(
            json.dumps({"version": 1, "effective_apps": {"codex@work": "custom", "pi": "off"}})
        )
        catalog = await client.call_tool("recommend_seat", {})
        assert _payload(catalog.structured_content)["mode"] == "custom"
        selected = await client.call_tool(
            "recommend_seat",
            {"tasks": [{"task": "review", "access": "read", "seat": "review-quick"}]},
        )
        assert _payload(selected.structured_content)["results"][0]["seat"] == "review-quick"
        disabled = _t3_seats_doc().model_copy(update={"bosses": []})
        (tmp_path / "t3-seats.json").write_text(disabled.model_dump_json())
        assert (await client.call_tool("recommend_seat", {})).is_error


async def test_t3_main_sub_boss_and_child_unified_recommend_seat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_leaf_fake_claude(tmp_path, monkeypatch)
    _write_t3_env(tmp_path, monkeypatch, enabled=True, picker="boss", auto_specialists=True)

    def probe(_i: str, _m: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    def models(_i: str) -> InstanceModels:
        return InstanceModels(driver="codex", slugs=frozenset({"m-read", "m-write"}))

    monkeypatch.setattr(t3_recommend, "probe_for", lambda: probe)
    monkeypatch.setattr(t3_recommend, "instance_models", models)

    # 1. T3 main thread: swarm_role="sub_boss" issues sub-boss brief_suffix and rejects invalid targets.
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-1")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        main_sub = _payload(
            (
                await client.call_tool(
                    "recommend_seat",
                    {
                        "tasks": [
                            {
                                "task": "协调子模块改动",
                                "access": "write",
                                "seat": "worker-easy",
                                "swarm_role": "sub_boss",
                            }
                        ]
                    },
                )
            ).structured_content
        )
        assert main_sub["brief_suffix"] == t3_recommend.T3_SUB_BOSS_ZH
        assert "brief_suffix" not in main_sub["results"][0]

        for bad_item, expected in (
            (
                {"task": "x", "access": "read", "bot": "analyst", "swarm_role": "sub_boss"},
                "Specialists cannot delegate",
            ),
            (
                {
                    "task": "x",
                    "access": "read",
                    "seat": "review-main",
                    "swarm_role": "sub_boss",
                },
                "Review slots",
            ),
            (
                {
                    "task": "x",
                    "access": "write",
                    "seat": "image-generator",
                    "swarm_role": "sub_boss",
                },
                "Image seats",
            ),
            (
                {
                    "task": "x",
                    "access": "write",
                    "seat": "worker-easy",
                    "remote": True,
                    "swarm_role": "sub_boss",
                },
                "Remote tasks",
            ),
            (
                {
                    "task": "x",
                    "access": "write",
                    "remote": True,
                    "swarm_role": "worker",
                },
                "Remote tasks",
            ),
            (
                {
                    "task": "x",
                    "access": "write",
                    "seat": "worker-easy",
                    "remote": True,
                },
                "remote=true",
            ),
            (
                {
                    "task": "x",
                    "access": "read",
                    "bot": "analyst",
                    "remote": True,
                },
                "remote=true",
            ),
        ):
            res = await client.call_tool("recommend_seat", {"tasks": [bad_item]})
            assert res.is_error and expected in str(res.content), (bad_item, res.content)

        # Remote peer-boss dispatch succeeds without seat/bot/swarm_role even under picker=boss.
        remote_ok = _payload(
            (
                await client.call_tool(
                    "recommend_seat",
                    {"tasks": [{"task": "在目标机跑校验", "access": "write", "remote": True}]},
                )
            ).structured_content
        )
        remote_item = remote_ok["results"][0]
        assert remote_item["status"] == "selected"
        assert "candidates" not in remote_item and "seat" not in remote_item
        assert remote_ok["brief_suffix"] == t3_recommend.T3_REMOTE_PEER_BOSS_ZH
        assert "brief_suffix" not in remote_item
        assert remote_ok["next"] == t3_recommend.T3_REMOTE_PEER_BOSS_NEXT

    # 2. T3 child thread: unified recommend_seat (ordinary T3 seat + specialist), hard refusals on forbidden scopes.
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:sub-boss-1")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        catalog = _payload((await client.call_tool("recommend_seat", {})).structured_content)
        cat_seat_ids = {
            sid
            for group in catalog["seats"]
            for sid in (
                group.get("seats", {}).values() if "seats" in group else [group.get("seat")]
            )
        }
        assert "worker-easy" in cat_seat_ids
        assert "image-generator" not in cat_seat_ids
        assert catalog["review"] == ["review-main", "review-quick", "review-verify"]
        review_task = {"task": "review", "access": "read", "seat": "review-main"}
        for slot in catalog["review"]:
            task = dict(review_task, seat=slot)
            review = await client.call_tool("recommend_seat", {"tasks": [task]})
            assert not review.is_error, review.content
            review_payload = _payload(review.structured_content)
            picked = review_payload["results"][0]
            assert picked["candidates"][0]["target"]["model"] == "m-rev"
            assert "No delegation" in review_payload["brief_suffix"]
            assert t3_recommend.READ_ONLY_INSTRUCTIONS in review_payload["brief_suffix"]
            assert "brief_suffix" not in picked
        assert any(b["id"] == "analyst" for b in catalog["bots"])

        mixed = _payload(
            (
                await client.call_tool(
                    "recommend_seat",
                    {
                        "tasks": [
                            {"task": "edit file", "access": "write", "seat": "worker-easy"},
                            {"task": "analyze data", "access": "read", "bot": "analyst"},
                        ]
                    },
                )
            ).structured_content
        )
        assert mixed["results"][0]["candidates"][0]["target"]["model"] == "m-write"
        assert "brief_suffix" not in mixed
        assert mixed["results"][0]["brief_suffix"] == t3_recommend.T3_CHILD_IDENTITY_SUFFIX
        assert "brief_suffix" not in mixed["results"][1]
        assert mixed["results"][1]["start_bot"] == {"bot": "analyst", "access": "read"}
        assert "before ending your current turn" in mixed["next"]

        for bad_item, expected in (
            (
                {
                    "task": "nest",
                    "access": "write",
                    "seat": "worker-easy",
                    "swarm_role": "sub_boss",
                },
                "another sub_boss",
            ),
            ({"task": "rev", "access": "write", "seat": "review-main"}, "read-only"),
            ({"task": "rev", "access": "read", "seat": "security-reviewer"}, "review-verify"),
            (dict(review_task, may_implement=True), "may_implement"),
            (dict(review_task, swarm_role="sub_boss"), "another sub_boss"),
            ({"task": "img", "access": "write", "seat": "image-generator"}, "image generation"),
            (
                {"task": "rem", "access": "read", "seat": "explorer-easy", "remote": True},
                "remote tasks",
            ),
        ):
            res = await client.call_tool("recommend_seat", {"tasks": [bad_item]})
            assert res.is_error and expected in str(res.content), (bad_item, res.content)

        # Only an unstaged read may suggest review slots. Child calls never suggest images.
        for staged in (False, True):
            missing = await client.call_tool(
                "recommend_seat",
                {"tasks": [{"task": "missing", "access": "read", "may_implement": staged}]},
            )
            assert missing.is_error and "image-generator" not in str(missing.content)
            assert ("review-main" in str(missing.content)) is not staged
        missing_seat = await client.call_tool(
            "recommend_seat",
            {"tasks": [{"task": "missing seat", "access": "write"}]},
        )
        assert missing_seat.is_error
        missing_msg = str(missing_seat.content)
        assert "image-generator" not in missing_msg
        assert "review slots" not in missing_msg


async def test_t3_child_auto_specialists_switch_controls_auto_not_explicit_bot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_leaf_fake_claude(tmp_path, monkeypatch)
    _write_t3_env(tmp_path, monkeypatch, enabled=True, picker="decision", auto_specialists=False)

    def probe(_i: str, _m: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    def models(_i: str) -> InstanceModels:
        return InstanceModels(driver="codex", slugs=frozenset({"m-read", "m-write"}))

    monkeypatch.setattr(t3_recommend, "probe_for", lambda: probe)
    monkeypatch.setattr(t3_recommend, "instance_models", models)

    seen_options: list[list[str]] = []

    async def fake_decide(_cfg: Any, questions: Any) -> list[ChoiceAnswer]:
        answers: list[ChoiceAnswer] = []
        for q in questions:
            keys = list(q.options)
            seen_options.append(keys)
            chosen = "bot:analyst" if "bot:analyst" in keys else keys[0]
            answers.append(ChoiceAnswer(choice=chosen, probabilities={chosen: 0.9}, confidence=0.9))
        return answers

    monkeypatch.setattr(
        t3_recommend,
        "_decision_config",
        lambda: t3_recommend.seat_recommendation.DecisionModelConfig("gemini", "g-dec"),
    )
    monkeypatch.setattr(t3_recommend.seat_recommendation, "decide_seats", fake_decide)

    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:sub-boss-auto")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        # auto_specialists=False: auto excludes bot:analyst, explicit bot still works.
        res_off = _payload(
            (
                await client.call_tool(
                    "recommend_seat",
                    {
                        "tasks": [
                            {"task": "analyze", "access": "read"},
                            {"task": "analyze explicit", "access": "read", "bot": "analyst"},
                        ]
                    },
                )
            ).structured_content
        )
        assert "candidates" in res_off["results"][0]
        assert "start_bot" not in res_off["results"][0]
        assert res_off["results"][1]["start_bot"] == {"bot": "analyst", "access": "read"}
        assert all("bot:analyst" not in opts for opts in seen_options)

        # Turn auto_specialists=True: bot:analyst now enters auto candidates alongside ordinary seats.
        (tmp_path / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": "split", "auto_specialists": True}),
            encoding="utf-8",
        )
        seen_options.clear()
        res_on = _payload(
            (
                await client.call_tool(
                    "recommend_seat",
                    {"tasks": [{"task": "analyze", "access": "read"}]},
                )
            ).structured_content
        )
        assert res_on["results"][0]["start_bot"] == {"bot": "analyst", "access": "read"}
        assert any("bot:analyst" in opts for opts in seen_options)
        assert not any(key.startswith("review-") for opts in seen_options for key in opts)

        # Even with a configured review slot as the only seat, auto cannot choose it.
        doc = _t3_seats_doc().model_copy(update={"seats": []})
        (tmp_path / "t3-seats.json").write_text(doc.model_dump_json())
        (tmp_path / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": "split", "auto_specialists": False})
        )
        automatic = await client.call_tool(
            "recommend_seat", {"tasks": [{"task": "review", "access": "read"}]}
        )
        assert _payload(automatic.structured_content)["results"][0]["status"] == "unavailable"


async def test_t3_child_start_bot_prompt_cancel_and_shutdown_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_leaf_fake_claude(tmp_path, monkeypatch)
    work = _write_t3_env(tmp_path, monkeypatch, enabled=True, picker="boss", auto_specialists=True)
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:sub-boss-life")
    t3.reset_t3_mode_cache()

    # 1. Non-blocking start_bot reminds to settle before turn end; specialist runs as strict leaf.
    async with Client(mcp) as client:
        started = _payload(
            (
                await client.call_tool(
                    "start_bot",
                    {
                        "bot": "analyst",
                        "prompt": "hello",
                        "cwd": str(work),
                        "manager_session_id": "t3-sub-life",
                        "wait": False,
                    },
                )
            ).structured_content
        )
        assert "before ending your current turn" in started["next"]
        waited = _payload(
            (
                await client.call_tool(
                    "wait",
                    {"ids": [started["invocation_id"]], "manager_session_id": "t3-sub-life"},
                )
            ).structured_content
        )
        assert waited["updates"][0]["status"] == "succeeded"
        assert waited["updates"][0]["output"] == "leaf-ok:hello"

        # 2. Native prompt round-trip from specialist back to T3 sub-boss.
        prompt_run = _payload(
            (
                await client.call_tool(
                    "start_bot",
                    {
                        "bot": "analyst",
                        "prompt": "prompt-test",
                        "cwd": str(work),
                        "manager_session_id": "t3-sub-life",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        upd = prompt_run["wait"]["updates"][0]
        assert upd["reason"] == "prompt_pending"
        pid = upd["prompts"][0]["prompt_id"]
        ans = await client.call_tool(
            "answer_prompt",
            {
                "invocation_id": prompt_run["invocation_id"],
                "prompt_id": pid,
                "answers": {"Color?": "blue"},
                "manager_session_id": "t3-sub-life",
            },
        )
        assert not ans.is_error, ans.content
        done = _payload(
            (
                await client.call_tool(
                    "wait",
                    {"ids": [prompt_run["invocation_id"]], "manager_session_id": "t3-sub-life"},
                )
            ).structured_content
        )
        assert done["updates"][0]["status"] == "succeeded"
        assert done["updates"][0]["output"] == "answered-blue"

        # 3. Explicit cancel stops a running specialist cleanly.
        cancel_marker = tmp_path / "cancel-pid"
        hanging = _payload(
            (
                await client.call_tool(
                    "start_bot",
                    {
                        "bot": "analyst",
                        "prompt": f"hang:{cancel_marker}",
                        "cwd": str(work),
                        "manager_session_id": "t3-sub-life",
                        "wait": False,
                    },
                )
            ).structured_content
        )
        deadline = time.monotonic() + 10.0
        while not cancel_marker.is_file() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert cancel_marker.is_file()
        cancelled = _payload(
            (await client.call_tool("cancel", {"id": hanging["invocation_id"]})).structured_content
        )
        assert cancelled["invocation"]["status"] == "cancelled", cancelled

    # 4. Simulated T3 sub-boss cancellation / abnormal exit (MCP server lifespan shutdown)
    # terminates running specialists with zero orphans left behind.
    orphan_marker = tmp_path / "orphan-pid"
    async with Client(mcp) as client:
        await client.call_tool(
            "start_bot",
            {
                "bot": "analyst",
                "prompt": f"hang:{orphan_marker}",
                "cwd": str(work),
                "manager_session_id": "t3-sub-crash",
                "wait": False,
            },
        )
        deadline = time.monotonic() + 10.0
        while not orphan_marker.is_file() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert orphan_marker.is_file()
        child_pid = int(orphan_marker.read_text(encoding="utf-8").strip())
    # Exiting Client(mcp) closes the server lifespan and must kill the running specialist.
    if sys.platform != "win32":
        deadline = time.monotonic() + 5.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            await asyncio.sleep(0.05)
        assert not alive, f"Specialist process {child_pid} leaked after T3 sub-boss exit"


_AGN_SWARM_BOT_FAKE = r"""
import json, os, sys, uuid
from agentnave.collab import worker_cli

prompt = sys.stdin.read()
task, _, _ = prompt.partition(SEPARATOR)
task = task.strip()
session = next((arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--resume=")), None)
session = session or "agn-" + uuid.uuid4().hex[:8]

def call(action, **kwargs):
    return worker_cli.call_channel(dict(action=action, **kwargs), timeout=12)

def done(reply):
    print(json.dumps({"type": "result", "result": reply, "session_id": session, "num_turns": 1, "is_error": False}))
    sys.exit(0)

if "<swarm_updates>" in task:
    done("parent-got:" + task)

if task == "boss-bot":
    listed = call("list-seats")
    assert listed["ok"] and listed["auto_specialists"] is False, listed
    assert [b["bot"] for b in listed["bots"]] == ["analyst"], listed
    rec = call("recommend-seat", prompt="analyze", access="read", bot="analyst")
    assert rec["ok"] and rec["bot"] == "analyst", rec
    disp = call("dispatch", prompt="analyze-task", access="read", bot="analyst")
    assert disp["ok"] and disp["bot"] == "analyst" and disp["status"] == "queued_for_launch", disp
    done("dispatched-specialist")

# Specialist leaf: must NOT be able to dispatch or list seats!
for forbidden in ("dispatch", "list-seats", "recommend-seat"):
    res = call(forbidden, prompt="x", access="read", seat="worker-easy")
    assert not res.get("ok"), (forbidden, res)
done("specialist-leaf-done:" + task)
"""


async def test_agn_sub_boss_dispatches_specialist_leaf_under_low_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("T3CODE_THREAD_ID", raising=False)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    t3.reset_t3_mode_cache()
    work = tmp_path / "work"
    work.mkdir()
    bots_root = tmp_path / "bots-home"
    spec_dir = bots_root / "analyst"
    spec_dir.mkdir(parents=True)
    (spec_dir / "PERSONA.md").write_text("You are Analyst.", encoding="utf-8")

    (tmp_path / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": "split", "auto_specialists": False}),
        encoding="utf-8",
    )
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {
                "version": 1,
                "max_running": 1,
                "account_concurrency": {"claude": 1},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "bots.json").write_text(
        json.dumps(
            {
                "version": 3,
                "root": str(bots_root),
                "bots": [
                    {
                        "id": "analyst",
                        "name": "Analyst",
                        "description": "Data analysis specialist",
                        "provider": "claude",
                        "model": "fake-m",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    write_group_seats(
        tmp_path / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "auto_specialists": False,
            "enabled_roles": ["worker"],
            "worker": {"easy": {"provider": "claude", "model": "fake-m"}},
        },
    )

    bin_dir = tmp_path / "fake-bin-agn"
    bin_dir.mkdir(exist_ok=True)
    write_fake_cli(
        bin_dir,
        "claude",
        _AGN_SWARM_BOT_FAKE.replace("SEPARATOR", repr(TASK_SEPARATOR)),
    )
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(ClaudeAdapter, "prepare", print_command)

    async with Client(mcp) as client:
        started = _payload(
            (
                await client.call_tool(
                    "start_agent",
                    {
                        "tasks": [
                            {
                                "role": "check",
                                "prompt": "boss-bot",
                                "seat": "worker-easy",
                                "access": "read",
                                "swarm_role": "sub_boss",
                            }
                        ],
                        "cwd": str(work),
                        "manager_session_id": "agn-swarm-bot-1",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        upd = started["wait"]["updates"][0]
        assert upd["status"] == "succeeded", upd
        assert "specialist-leaf-done:analyze-task" in upd["output"]
        assert "analyst" in upd["output"]


async def test_t3_child_workspace_pinned_blocks_spoofed_manager_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A T3 delegated child cannot spoof another workspace's manager_session_id (ADR-0161)."""
    _install_leaf_fake_claude(tmp_path, monkeypatch)
    work = _write_t3_env(tmp_path, monkeypatch, enabled=True, picker="boss", auto_specialists=True)

    # 1. Parent T3 main thread runs a specialist under workspace "t3-main-parent".
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-parent")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        parent_run = _payload(
            (
                await client.call_tool(
                    "start_bot",
                    {
                        "bot": "analyst",
                        "prompt": "parent-secret",
                        "cwd": str(work),
                        "manager_session_id": "t3-main-parent",
                        "wait": True,
                    },
                )
            ).structured_content
        )
        parent_upd = parent_run["wait"]["updates"][0]
        assert parent_upd["status"] == "succeeded"
        parent_msg_id = parent_upd["message_id"]
        parent_sess_id = parent_upd["session_id"]
        parent_inv_id = parent_run["invocation_id"]
        parent_conv_id = parent_run["conversation_id"]

    # 2. T3 child thread attempts to spoof manager_session_id="t3-main-parent".
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:child-iso")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        # Cannot forward parent's message even when passing parent's manager_session_id.
        spoof_fwd = await client.call_tool(
            "start_bot",
            {
                "bot": "analyst",
                "prompt": "steal",
                "cwd": str(work),
                "forward": [parent_msg_id],
                "manager_session_id": "t3-main-parent",
                "wait": True,
            },
        )
        assert spoof_fwd.is_error

        # Cannot resume parent's specialist session even when passing parent's manager_session_id.
        spoof_resume = await client.call_tool(
            "start_bot",
            {
                "bot": "analyst",
                "prompt": "hijack",
                "cwd": str(work),
                "session_id": parent_sess_id,
                "manager_session_id": "t3-main-parent",
                "wait": True,
            },
        )
        assert spoof_resume.is_error

        # Cannot cancel_queue or reply to parent's invocation even when spoofing manager_session_id.
        for mode, extra in (
            ("cancel_queue", {}),
            ("reply", {"ask_id": "ask-1", "message": "spoof"}),
        ):
            spoof_send = await client.call_tool(
                "send_to_agent",
                {
                    "invocation_id": parent_inv_id,
                    "mode": mode,
                    "manager_session_id": "t3-main-parent",
                    **extra,
                },
            )
            assert spoof_send.is_error

        # Plain start_bot from child succeeds, pinned to child's T3CODE_THREAD_ID workspace
        # rather than polluting t3-main-parent.
        child_own = await client.call_tool(
            "start_bot",
            {
                "bot": "analyst",
                "prompt": "child-own-task",
                "cwd": str(work),
                "manager_session_id": "t3-main-parent",
                "wait": True,
            },
        )
        assert not child_own.is_error, child_own.content
        child_conv_id = _payload(child_own.structured_content)["conversation_id"]
        assert child_conv_id != parent_conv_id

    # 3. Verify parent workspace only contains its own conversation, not the child's.
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-parent")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        listed = _payload(
            (
                await client.call_tool(
                    "list",
                    {"scope": "mine", "manager_session_id": "t3-main-parent"},
                )
            ).structured_content
        )
        conv_ids = {item["conversation_id"] for item in listed.get("conversations", ())}
        assert parent_conv_id in conv_ids
        assert child_conv_id not in conv_ids


async def test_t3_review_resolves_specialist_task_ids_and_rejects_unknown_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_leaf_fake_claude(tmp_path, monkeypatch)
    work = _write_t3_env(tmp_path, monkeypatch)
    bots = tmp_path / "bots.json"
    bots.write_text(bots.read_text(encoding="utf-8").replace("fake-m", "sonnet"), encoding="utf-8")
    main: list[dict[str, object]] = [
        {"instance": "inst-a", "model": "claude-opus-5-5", "options": []},
        {"instance": "inst-b", "model": "gpt-6", "options": []},
    ]
    (tmp_path / "review-slots.json").write_text(
        json.dumps({"version": 1, "t3": {"review-main": main}})
    )

    def probe(_i: str, _m: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    monkeypatch.setattr(t3_recommend, "probe_for", lambda: probe)
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:lead")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:

        async def recommend(implementer: str) -> Any:
            task = {"task": "review", "access": "read", "seat": "review-main"}
            return await client.call_tool(
                "recommend_seat", {"tasks": [{**task, "implementers": [implementer]}]}
            )

        started = await client.call_tool(
            "start_bot",
            {"bot": "analyst", "prompt": "write it", "cwd": str(work), "access": "write"},
        )
        assert not started.is_error, started.content
        handle = _payload(started.structured_content)["invocation_id"]
        await client.call_tool("wait", {"ids": [handle]})
        found = await recommend(handle)
        assert not found.is_error, found.content
        [item] = _payload(found.structured_content)["results"]
        assert item["candidates"][0]["target"]["model"] == "gpt-6"
        [implementer] = item["review_family"]["implementers"]
        assert implementer["source"] == "task" and implementer["family"] == "Claude"

        unknown = await recommend("00000000-0000-4000-8000-000000000000")
        assert unknown.is_error and "not a task of this workspace" in str(unknown.content)


async def test_t3_main_thread_names_its_specialist_task_by_its_own_chat_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_leaf_fake_claude(tmp_path, monkeypatch)
    work = _write_t3_env(tmp_path, monkeypatch)
    bots = tmp_path / "bots.json"
    bots.write_text(bots.read_text(encoding="utf-8").replace("fake-m", "sonnet"), encoding="utf-8")
    main: list[dict[str, object]] = [
        {"instance": "inst-a", "model": "claude-opus-5-5", "options": []},
        {"instance": "inst-b", "model": "gpt-6", "options": []},
    ]
    (tmp_path / "review-slots.json").write_text(
        json.dumps({"version": 1, "t3": {"review-main": main}})
    )

    def probe(_i: str, _m: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    monkeypatch.setattr(t3_recommend, "probe_for", lambda: probe)
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-parent")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        started = await client.call_tool(
            "start_bot",
            {
                "bot": "analyst",
                "prompt": "write it",
                "cwd": str(work),
                "access": "write",
                "manager_session_id": "codex-chat",
            },
        )
        assert not started.is_error, started.content
        handle = _payload(started.structured_content)["invocation_id"]
        await client.call_tool("wait", {"ids": [handle]})
        item = {
            "task": "review",
            "access": "read",
            "seat": "review-main",
            "implementers": [handle],
        }
        # The older single-item form keeps the chat id too.
        for arguments in ({"tasks": [item]}, item):
            found = await client.call_tool(
                "recommend_seat", {**arguments, "manager_session_id": "codex-chat"}
            )
            assert not found.is_error, found.content
            [result] = _payload(found.structured_content)["results"]
            assert result["candidates"][0]["target"]["model"] == "gpt-6"
            for other in ({"manager_session_id": "someone-else"}, {}):
                refused = await client.call_tool("recommend_seat", {**arguments, **other})
                assert refused.is_error and "not a task of this workspace" in str(refused.content)

        # A delegated child stays bound to its own thread whatever id it passes.
        monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:other")
        t3.reset_t3_mode_cache()
        refused = await client.call_tool(
            "recommend_seat", {"tasks": [item], "manager_session_id": "codex-chat"}
        )
        assert refused.is_error and "not a task of this workspace" in str(refused.content)
