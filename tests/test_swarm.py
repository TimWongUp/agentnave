"""Public MCP dispatch through a real subprocess and its authenticated channel."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, cast

import pytest
from conftest import write_group_seats
from fake_cli import write_fake_cli
from mcp.client import Client

from agentnave import mcp_runtime
from agentnave.core import TASK_SEPARATOR
from agentnave.mcp_server import mcp
from agentnave.models import Host

pytestmark = pytest.mark.asyncio


_FAKE = r"""
import json, os, sys, time, uuid, subprocess, html
from pathlib import Path
from agentnave.collab import worker_cli
prompt=sys.stdin.buffer.read().decode()
task,_,note=prompt.partition(SEPARATOR)
task=task.strip()
session=next((arg.split('=',1)[1] for arg in sys.argv if arg.startswith('--resume=')),None)
session=session or 'fake-'+uuid.uuid4().hex
def call(action,**kwargs):
    return worker_cli.call_channel(dict(action=action,**kwargs),timeout=12)
def dispatch(prompt,**kwargs):
    data=call('dispatch',prompt=prompt,access='read',**kwargs)
    assert data.get('status')=='queued_for_launch',data
    return data['invocation_id']
def done(reply):
    print(json.dumps(dict(type='result',result=reply,session_id=session,num_turns=1,is_error=False)))
    sys.exit(0)

if task.startswith("plain"):
    assert 'Sub-Boss' not in note and '子 Boss' not in note
    assert not call("list-seats")['ok']
    done('ordinary')
if '<swarm_updates>' in task:
    data=json.loads(html.unescape(task.split('<swarm_updates>',1)[1].split('</swarm_updates>',1)[0]))
    event=data['events'][0]
    handle=event['invocation_id']
    if event['event']=='child_ask':
        assert event['question']=='which?'
        reply=call('ask',question='Escalated?')
        assert reply.get('reply')=='blue',reply
        assert call('reply',invocation_id=handle,ask_id=event['ask_id'],message='blue')['ok']
        done("clarified")
    if event.get('output')=='first':
        dispatch('again',session_id=event['session_id'])
        done('rework')
    done(json.dumps(data))

if task.startswith("boss-"):
    assert 'Sub-Boss' in note or '子 Boss' in note, note
    seats=call('list-seats')
    assert seats['ok'] and any(s['seat']=='worker-easy' for s in seats['seats']),seats
    for field in ('cwd','account','provider_options','provider','forward','swarm_role','parent_invocation_id'):
        assert not call('dispatch',seat='worker-easy',prompt='x',access='read',**{field:'x'})['ok']
    assert not call('dispatch',seat='worker-easy',prompt='x',access='write')['ok']
    assert not call('dispatch',seat='worker-easy',prompt=os.environ['AGENTNAVE_WORKER_AUTH'],access='read')['ok']
    assert not call('cancel',invocation_id='not-mine')['ok']
    if task=='boss-auto':
        assert call('recommend-seat',prompt='read',access='read')['seat']=='worker-easy'
    handle=dispatch(task[5:],seat='auto' if task=='boss-auto' else 'worker-easy')
    assert call('status',invocation_id=handle)['child']['status']=='queued_for_launch'
    if task=='boss-slow':
        dispatch('never',seat='worker-easy')
    done('not final')
if task.startswith('resume '):
    dispatch('again',session_id=task.split()[1])
    done('rework')
if task.startswith('foreign '):
    response=call('dispatch',session_id=task.split()[1],prompt='x',access='read')
    assert response['code']=='session_not_in_group',response
    done('denied')
assert not call('dispatch',seat='worker-easy',prompt='x',access='read')['ok']
assert not call('list-seats')['ok']
if task=='ask':
    reply=call('ask',question='which?')
    done(reply['reply'])
if task=='slow':
    Path('ready').touch()
    time.sleep(60)
if task=='fail':
    sys.exit(1)
if task=='never':
    Path('unexpected').touch()
if task=='again':
    assert any(a.startswith('--resume=') for a in sys.argv)
done(task)
"""


@pytest.fixture
def swarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    write_fake_cli(tmp_path, "claude", f"SEPARATOR={TASK_SEPARATOR!r}\n" + _FAKE)
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "enabled_roles": ["worker"],
            "worker": {"easy": {"provider": "claude", "model": "sonnet"}},
        },
    )
    _limit(1)
    cwd = tmp_path / "work"
    cwd.mkdir()
    return cwd


def _limit(n: int) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    (root / "settings.json").write_text(
        json.dumps({"version": 1, "max_running": n, "account_concurrency": {"claude": n}})
    )


async def _call(client: Client, tool: str, **kwargs: Any) -> dict[str, Any]:
    async with asyncio.timeout(25):
        response = await client.call_tool(tool, kwargs)
    assert not response.is_error, response.content
    return cast(dict[str, Any], response.structured_content)


def _task(prompt: str, **kwargs: Any) -> dict[str, Any]:
    return {
        "prompt": prompt,
        "seat": "worker-easy",
        "access": "read",
        "swarm_role": "sub_boss",
        **kwargs,
    }


async def _start(
    client: Client,
    cwd: Path,
    prompt: str,
    *,
    manager_session_id: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"tasks": [_task(prompt, **kwargs)], "cwd": str(cwd)}
    if manager_session_id is not None:
        payload["manager_session_id"] = manager_session_id
    return await _call(client, "start_agent", **payload)


async def _result(client: Client, handle: str) -> dict[str, Any]:
    waited = await _call(client, "wait", ids=[handle])
    assert waited["all_finished"], waited
    update = waited["updates"][0]
    assert update["status"] == "succeeded", update
    return cast(dict[str, Any], update)


async def test_low_capacity_question_and_resume(swarm: Path) -> None:
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-ask", role="组长", manager_session_id="test-chat")
        handle = start["invocation_id"]
        waiting = await _call(client, "wait")
        assert not waiting["all_finished"], waiting
        update = waiting["updates"][0]
        assert update["invocation_id"] == handle and update["status"] == "running"
        assert update["reason"] == "worker_ask_pending"
        assert update["worker_asks"][0]["question"] == "Escalated?"
        assert not (await _call(client, "list_invocations"))["restart_safe"]
        await _call(
            client,
            "send_to_agent",
            mode="reply",
            invocation_id=handle,
            ask_id=update["worker_asks"][0]["ask_id"],
            message="blue",
            manager_session_id="test-chat",
        )
        result = await _result(client, handle)
        assert json.loads(result["output"])["events"][0]["output"] == "blue"
        child = result["swarm"]["children"][0]
        assert child["status"] == "succeeded"
        history = await _call(client, "read_conversation", conversation_id=child["conversation_id"])
        task = history["tasks"][0]
        assert task["swarm_role"] == "worker" and task["delegation_depth"] == 2
        assert task["parent_invocation_id"] == handle == task["root_invocation_id"]
        assert task["dispatched_by"] == "组长"
        assert task["dispatched_by_invocation_id"] == handle
        parent = await _call(client, "read_conversation", conversation_id=start["conversation_id"])
        assert [t.get("turn_index", 1) for t in parent["tasks"]] == [1, 2, 3]
        assert all(
            t["invocation_id"] == handle and t["swarm_role"] == "sub_boss" for t in parent["tasks"]
        )
        assert "swarm_phase" not in parent["tasks"][-1]
        assert "swarm_pending_asks" not in parent["tasks"][-1]
        assert (await _call(client, "wait", wait_seconds=0))["all_finished"]
        listed = await _call(client, "list_invocations")
        assert all(t["result_read"] for t in listed["invocations"])
        assert listed["restart_safe"], listed


async def test_rework_group_boundary_and_role_exit(swarm: Path) -> None:
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-first")
        result = await _result(client, start["invocation_id"])
        first, again = result["swarm"]["children"]
        assert first["session_id"] == again["session_id"]
        assert first["conversation_id"] == again["conversation_id"]
        assert first["dispatched_by"] == "worker-easy"
        assert first["dispatched_by_invocation_id"] == start["invocation_id"]
        assert json.loads(result["output"])["events"][0]["output"] == "again"
        child_history = await _call(
            client, "read_conversation", conversation_id=first["conversation_id"]
        )
        assert all(
            task["dispatched_by"] == "worker-easy"
            and task["dispatched_by_invocation_id"] == start["invocation_id"]
            for task in child_history["tasks"]
        )
        foreign_history = await client.call_tool(
            "read_conversation",
            {
                "conversation_id": first["conversation_id"],
                "manager_session_id": "swarm-b",
            },
        )
        assert foreign_history.is_error and (
            "different manager session" in str(foreign_history.content)
            or "inaccessible conversation_id" in str(foreign_history.content)
        )
        session = first["session_id"]
        foreign = await _start(client, swarm, "foreign " + session)
        assert (await _result(client, foreign["invocation_id"]))["output"] == "denied"
        resumed = await _start(client, swarm, "resume " + session, session_id=result["session_id"])
        received = await _result(client, resumed["invocation_id"])
        assert received["swarm"]["children"][0]["session_id"] == session
        ordinary = await _start(
            client,
            swarm,
            "plain sub_boss",
            session_id=result["session_id"],
            swarm_role=None,
            enable_worker_channel=True,
        )
        final = await _result(client, ordinary["invocation_id"])
        assert final["output"] == "ordinary" and "swarm" not in final
        ordinary_history = await _call(
            client, "read_conversation", conversation_id=ordinary["conversation_id"]
        )
        assert ordinary_history["tasks"][-1].get("swarm_role") is None
        assert "dispatched_by" not in ordinary_history["tasks"][-1]


async def test_cancel_tree_and_reuse_account(swarm: Path) -> None:
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-slow")
        async with asyncio.timeout(15):
            while not (swarm / "ready").is_file():
                await asyncio.sleep(0.05)
        snapshot = await _call(client, "wait", wait_seconds=0)
        assert len(snapshot["updates"]) == 1
        group = snapshot["updates"][0]["swarm"]
        assert group["phase"] == "waiting_children"
        assert [c["status"] for c in group["children"]] == ["running", "queued_for_launch"]
        result = await _call(client, "cancel", id=start["invocation_id"])
        assert result["invocation"]["status"] == "cancelled"
        assert not (swarm / "unexpected").exists()
        next_run = await _start(client, swarm, "boss-fail")
        failure = await _result(client, next_run["invocation_id"])
        assert json.loads(failure["output"])["events"][0]["status"] == "failed"
        assert all(
            item["result_read"] for item in (await _call(client, "list_invocations"))["invocations"]
        )


async def test_parallel_groups_and_plain_task(swarm: Path) -> None:
    _limit(3)
    async with Client(mcp) as client:
        start = await _call(
            client,
            "start_agent",
            cwd=str(swarm),
            tasks=[
                _task("boss-one"),
                _task("boss-two"),
                _task("plain sub_boss", swarm_role="worker"),
            ],
        )
        results = await _call(client, "wait", gather=True)
        assert results["all_finished"] and len(results["updates"]) == 3, results
        by_id = {r["invocation_id"]: r for r in results["updates"]}
        for index, expected in enumerate(("one", "two", "ordinary")):
            result = by_id[start["results"][index]["invocation_id"]]
            assert result["status"] == "succeeded", result
            if expected == "ordinary":
                assert result["output"] == expected and "swarm" not in result
            else:
                assert json.loads(result["output"])["events"][0]["output"] == expected


async def test_auto_decision_single_ordinary_seat(swarm: Path) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    file.write_text(json.dumps({**json.loads(file.read_text()), "picker": "decision"}))
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-auto", seat="auto")
        result = await _result(client, start["invocation_id"])
        assert result["swarm"]["children"][0]["seat"] == "worker-easy"
