"""Public MCP dispatch through a real subprocess and its authenticated channel."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
from conftest import write_group_seats
from fake_cli import write_fake_cli
from mcp.client import Client
from mcp_startup import client_after_startup

from agentnave import decision_engine, mcp_runtime, provider_health
from agentnave.adapters.base import PreparedCommand
from agentnave.adapters.claude import ClaudeAdapter, print_command
from agentnave.collab.sidecar import SwarmSpec, WorkerSidecar
from agentnave.core import TASK_SEPARATOR, InvocationManager, TurnContinuation
from agentnave.db import Database
from agentnave.decision_model import Answers, Choice, ChoiceAnswer, DecisionRequest, ScoreAnswer
from agentnave.mcp_server import mcp
from agentnave.models import Host, InvocationRequest, InvocationResult
from agentnave.seat_recommendation import RecommendationError
from agentnave.store import Conversation, TaskRecord
from agentnave.swarm import SwarmCoordinator
from agentnave.swarm_seats import SeatBrief, choose, list_seats, review_depth

pytestmark = pytest.mark.asyncio


_FAKE = r"""
import json, os, sys, time, uuid, subprocess, html
from pathlib import Path
from agentnave.collab import worker_cli
first=sys.stdin.readline()
# Runs that can be answered get one JSON line on an open stdin; the others get the text and EOF.
prompt=json.loads(first)['prompt'] if first.startswith('{"prompt"') else first+sys.stdin.read()
task,_,note=prompt.partition(SEPARATOR)
task=task.strip()
session=next((arg.split('=',1)[1] for arg in sys.argv if arg.startswith('--resume=')),None)
session=session or 'fake-'+uuid.uuid4().hex
def call(action,**kwargs):
    return worker_cli.call_channel(dict(action=action,**kwargs),timeout=12)
def cli(*args):
    return json.loads(subprocess.check_output(
        [sys.executable,'-m','agentnave.collab.worker_cli',*args],timeout=10))
def dispatch(prompt,access='read',**kwargs):
    if 'seat' in kwargs: kwargs['role']='verify work'
    data=call('dispatch',prompt=prompt,access=access,**kwargs)
    assert data.get('status')=='queued_for_launch',data
    return data['invocation_id']
def until(name):
    while not Path(name).exists():
        time.sleep(.02)
def emit(**event):
    print(json.dumps(event),flush=True)
def slots():
    return sum(p.name!='gate.lock' for p in Path(DATA,'account-slots','claude').glob('*/*.lock'))
def done(reply):
    print(json.dumps(dict(type='result',result=reply,session_id=session,num_turns=1,is_error=False)))
    sys.exit(0)

if task.startswith("plain"):
    assert 'Team lead' not in note and '组长' not in note
    assert not call("list-seats")['ok']
    done('ordinary')
if '<swarm_updates>' in task:
    data=json.loads(html.unescape(task.split('<swarm_updates>',1)[1].split('</swarm_updates>',1)[0]))
    if '<supervisor_guidance>' in task:
        guidance=json.loads(html.unescape(task.split('<supervisor_guidance>',1)[1].split('</supervisor_guidance>',1)[0]))
        Path('guidance').write_text(json.dumps(guidance),encoding='utf-8')
        if not data['events']:
            assert data['pending']
            Path('finish-child').touch()
            done('guided')
    event=data['events'][0]
    handle=event['invocation_id']
    if event['event']=='child_result':
        assert 'model' not in event and 'parent_invocation_id' not in event
        assert 'title' in event and 'dispatched_by_invocation_id' not in event
    if event.get('output','').endswith('BLOCKER'):
        assert event['output']=='评😀'*17000+'BLOCKER'
        assert 'truncated' not in event and 'next_offset' not in event
        assert event.get('capture_incomplete',False) is Path('incomplete').exists()
        event=call('status',invocation_id=handle,offset=0)['child']
        assert event['truncated']
        assert len(event['output'])==16000
        assert event['capture_incomplete'] is Path('incomplete').exists()
        assert call('status',invocation_id='not-mine',offset=0)['code']=='not_in_group'
        for invalid in ({'limit':16001},{'offset':-1},{'offset':True},{'limit':0}):
            assert call('status',invocation_id=handle,**invalid)['code']=='invalid_argument'
        report=event['output']
        page=event
        while page['truncated']:
            assert page['next_offset']==len(report)
            page=cli('status','--invocation',handle,'--offset',str(page['next_offset']),'--limit','9000')['child']
            assert page['total_chars']==event['total_chars'] and page['offset']==len(report)
            assert page['capture_incomplete'] is event['capture_incomplete']
            report+=page['output']
        assert report=='评😀'*17000+'BLOCKER' and len(report)==event['total_chars']
        done(call('cancel',invocation_id=handle)['status'])
    if event['event']=='child_prompt':
        Path('parent-slots').write_text(str(slots()))
        target=dict(invocation_id=handle,prompt_id=event['prompt_id'])
        mode=event['tool_input']
        if mode=='hold':
            Path('parent-holds').touch()
            time.sleep(60)
        if mode=='cancel':
            assert call('cancel',invocation_id=handle)['ok']
            done('cancelled it')
        if mode=='escalate':
            assert not call('answer-prompt',decision='allow',**target)['ok']
            reply=call('ask',question=handle+' '+event['prompt_id'])
            assert reply.get('reply')=='allowed',reply
            done('escalated')
        if mode in ('ignored','ignored-ask'):
            Path('parent-answered').touch()
            until('parent-ends')
            done('left open')
        answer=dict(answers={'Which?':'B'}) if mode=='question' else dict(decision='deny',reason='not now')
        receipt=call('answer-prompt',**target,**answer)
        assert receipt.get('ok'),receipt
        assert not call('answer-prompt',**target,**answer)['ok']
        if mode=='closed':
            Path('parent-answered').touch()
            until('parent-ends')
        done('answered')
    if event['event']=='child_ask':
        if event['question']=='deferred?':
            assert data['events'][-1]['event']=='child_result'
            done(json.dumps(dict(events=data['events'][1:])))
        assert event['question']=='which?'
        reply=call('ask',question='Escalated?')
        assert reply.get('reply')=='blue',reply
        assert call('reply',invocation_id=handle,ask_id=event['ask_id'],message='blue')['ok']
        done("clarified")
    if event.get('output')=='probe':
        reply=call('ask',question='Ready for recheck?')
        results={'status':call('status',invocation_id=handle)['child']['status']}
        if reply['reply']=='switched':
            results['review']=call('list-seats')['review']
            results['new']=call('dispatch',role='check',seat='review-main',prompt='new',access='read')
        results['resume']=call('dispatch',session_id=event['session_id'],prompt='again',access='read')
        done(json.dumps(results))
    if event.get('output')=='wrote':
        assert 'needs a review slot' in call('dispatch',role='check',seat='worker-easy',prompt='x',access='read',
            implementers=['gpt-6'])['error']
        reply=cli('dispatch','family-review','--role','review','--seat','review-main','--access','read',
            '--implementer',handle,'--implementer','grok-5')
        assert reply['ok'],reply
        done('sent')
    if event.get('output')=='reviewed':
        target=dict(session_id=event['session_id'],prompt='again')
        refused=call('dispatch',access='write',**target)
        assert 'read-only' in refused['error'],refused
        resumed=call('dispatch',access='read',**target)
        assert resumed['model']==call('status',invocation_id=handle)['child']['model'],resumed
        done('recheck')
    if event.get('output')=='first':
        dispatch('again',session_id=event['session_id'])
        done('rework')
    done(json.dumps(data))

if task in ('no-wait','timeout'):
    args=['--no-wait'] if task=='no-wait' else ['--timeout','0.05']
    ask=cli('ask','which?',*args)
    assert (task=='timeout')==bool(ask.get('timed_out'))
    assert cli('ask-status',ask['ask_id'])['status']=='pending'
    Path('pending').touch()
    until('answered')
    answer=cli('ask-status',ask['ask_id'])
    assert answer==cli('ask-status',ask['ask_id'])
    done(answer['reply'])
if task in ('lead-hold','lead-resumable'):
    if task=='lead-resumable':  # its session is known even when it is stopped
        emit(type='system',subtype='init',session_id=session)
    Path('lead-ready').touch()
    until('lead-finish')
    done('finished')
if task=="lead-blocked":
    emit(type='result',stop_reason='refusal',is_error=True)
    sys.exit(1)
if task=="start-failed":
    sys.exit(1)
if task in ('lead-only', 'lead-only named', 'lead-only art'):
    assert 'Team lead' in note or '组长' in note, note
    done("finished")
if task=="check-names":
    assert '--role' in note
    for seat in ('worker-easy','review-main','auto'):
        for extra in ({}, {'role':'   '}, {'role':'x'*41}, {'role':'bad\ntitle'}):
            bad=call('dispatch',seat=seat,prompt='leaf',access='read',**extra)
            assert not bad['ok'] and 'role' in bad['error'],bad
    reply=cli('dispatch','leaf','--seat','worker-easy','--access','read','--role','  check docs  ')
    assert reply['ok'],reply
    done('sent')
if task=="lead-auto":
    dispatch("leaf",seat="auto")
    done("delegated")
if task in ('review-probe','review-slow'):
    dispatch(task.partition('-')[2],seat='review-quick')
    done('sent')
if task=='family-lead':
    dispatch('wrote',seat='worker-easy',access='write')
    done('sent')
if task.startswith('depth '):
    numstat=Path('numstat').read_text(encoding='utf-8') if Path('numstat').exists() else '3\t1\tsrc/a.py\n'
    title,*extra=json.loads(task[6:])
    out=subprocess.run([sys.executable,'-m','agentnave.collab.worker_cli','recommend-seat',title,
        '--access','read','--numstat','-',*extra],input=numstat.encode(),capture_output=True,timeout=10)
    done(out.stdout.decode())
if task.startswith('misplaced '):
    done(json.dumps(call('dispatch',role='check',prompt='x',access='read',seat='auto',implementers=['gpt-6'])))
if task.startswith('review-one '):
    done(json.dumps(call('dispatch',role='check',seat=task.split()[1],prompt='reviewed',access='read')))
if task.startswith('review-group '):
    slot=task.split()[1]
    seats=call('list-seats')
    assert set(seats['review'])=={'review-main','review-quick','review-verify'},seats
    assert all(s['access']=='read' for s in seats['review'].values())
    refused=call('dispatch',role='check',seat=slot,prompt='write',access='write')
    assert 'read-only' in refused['error'],refused
    reply=call('dispatch',role='check',seat=slot,prompt='reviewed',access='read')
    if not reply['ok']:
        assert not seats['review'][slot]['available'],seats
        done(reply['error'])
    assert reply['seat']==slot and reply['access']=='read' and reply['model']=='opus',reply
    done('sent')
if task == 'dirty-lead':
    Path('first-turn').touch()
    dispatch('ok',seat='worker-easy')
    done('waiting')
if task.startswith("boss-"):
    assert 'Team lead' in note or '组长' in note, note
    seats=call('list-seats')
    assert seats['ok'] and [s['seat'] for s in seats['seats']]==['worker-easy'],seats
    refused=call('dispatch',role='check',seat='security-reviewer',prompt='x',access='read')
    assert 'review-verify' in refused['error'],refused
    for field in ('cwd','account','provider_options','provider','model','forward','swarm_role','parent_invocation_id'):
        assert not call('dispatch',role='check',seat='worker-easy',prompt='x',access='read',**{field:'x'})['ok']
    assert not call('dispatch',role='check',seat='worker-easy',prompt='x',access='write')['ok']
    assert not call('dispatch',role='check',seat='worker-easy',prompt=os.environ['AGENTNAVE_WORKER_AUTH'],access='read')['ok']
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
assert not call('dispatch',role='check',seat='worker-easy',prompt='x',access='read')['ok']
assert not call('list-seats')['ok']
if task=='reviewed':
    assert 'Read-only:' in note and 'No delegation' in note,note
if task=='ask':
    reply=call('ask',question='which?')
    done(reply['reply'])
if task.startswith('native-'):
    mode=task.partition('-')[2]
    question=mode=='question'
    emit(type='agentnave_prompt',prompt_id='d'*32,kind='question' if question else 'permission',
         tool_name='AskUserQuestion' if question else 'Bash',tool_input=mode,
         questions=[dict(question='Which?',options=[dict(label='A'),dict(label='B')])] if question else [])
    if mode in ('closed','ignored','ignored-ask'):
        until('close-prompt')
        if mode=='ignored-ask':
            assert call('ask',question='deferred?',wait_reply=False)['status']=='pending'
        emit(type='agentnave_prompt_closed',prompt_id='d'*32)
        until('finish')
        done('closed')
    line=sys.stdin.readline()
    assert line,'stdin closed without an answer'
    done(json.dumps(dict(answer=json.loads(line),slots=slots())))
if task=='report':
    report='评😀'*17000+'BLOCKER'
    if Path('incomplete').exists():
        # A complete result at the exact capture limit is conservatively marked incomplete.
        raw=json.dumps(dict(type='result',result=report,session_id=session,num_turns=1,is_error=False))
        sys.stdout.buffer.write(raw.encode().ljust(1024*1024-1)+b'\n')
        sys.exit(0)
    done(report)
if task=='guided':
    Path('ready').touch()
    until('finish-child')
    done('guided child')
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
def native_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the same fake CLI with its stdin open, as a Claude run that can be answered."""

    def prepare(self: ClaudeAdapter, request: InvocationRequest) -> PreparedCommand:
        return replace(
            print_command(self, request),
            stdin=(json.dumps({"prompt": request.prompt}) + "\n").encode(),
            keep_stdin_open=True,
        )

    monkeypatch.setattr(ClaudeAdapter, "prepare", prepare)


@pytest.fixture
def swarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    write_fake_cli(
        tmp_path, "claude", f"SEPARATOR={TASK_SEPARATOR!r}\nDATA={str(root)!r}\n" + _FAKE
    )
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "enabled_roles": ["worker"],
            "worker": {"easy": {"provider": "claude", "model": "sonnet"}},
        },
    )
    (root / "review-slots.json").write_text(
        json.dumps(
            {"version": 1, "local": {"review-main": {"provider": "claude", "model": "opus"}}}
        )
    )
    _limit(1)
    cwd = tmp_path / "work"
    cwd.mkdir()
    return cwd


def _limit(n: int, account: int | None = None) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    (root / "settings.json").write_text(
        json.dumps(
            {"version": 1, "max_running": n, "account_concurrency": {"claude": account or n}}
        )
    )


async def _call(client: Client, tool: str, **kwargs: Any) -> dict[str, Any]:
    async with asyncio.timeout(25):
        response = await client.call_tool(tool, kwargs)
    assert not response.is_error, response.content
    return cast(dict[str, Any], response.structured_content)


def _task(prompt: str, **kwargs: Any) -> dict[str, Any]:
    if "session_id" not in kwargs and "conversation_id" not in kwargs:
        kwargs.setdefault("role", "coordinate checks")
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
    waited = await _call(client, "wait", ids=[handle], detail="full")
    assert waited["all_finished"], waited
    update = waited["updates"][0]
    assert update["status"] == "succeeded", json.dumps(update, ensure_ascii=False)
    return cast(dict[str, Any], update)


def _saved_turns(cid: str) -> list[TaskRecord]:
    database = Database(Path(os.environ["AGENTNAVE_DATA_DIR"]))
    try:
        return database.load(cid)[0].tasks
    finally:
        database.close()


@pytest.mark.parametrize("mode", ["timeout", "no-wait"])
async def test_unattended_ask_can_retrieve_saved_answer(swarm: Path, mode: str) -> None:
    async with Client(mcp) as client:
        start = await _start(client, swarm, mode, manager_session_id="owner")
        await _until((swarm / "pending").exists)
        [update] = (await _call(client, "wait", manager_session_id="owner"))["updates"]
        [ask] = update["worker_asks"]
        receipt = await _call(
            client,
            "send_to_agent",
            invocation_id=start["invocation_id"],
            mode="reply",
            ask_id=ask["ask_id"],
            message="blue",
            manager_session_id="owner",
        )
        assert receipt["delivery_status"] == "queued"
        assert receipt["takes_effect"] == "next_wake"
        assert "ask-status" in receipt["next"]
        (swarm / "answered").touch()
        assert (await _result(client, start["invocation_id"]))["output"] == "blue"


@pytest.mark.parametrize("incomplete", [False, True])
async def test_report_pages_reach_tail_and_cancel_reports_terminal_status(
    swarm: Path, incomplete: bool
) -> None:
    if incomplete:
        (swarm / "incomplete").touch()
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-report")
        result = await _result(client, start["invocation_id"])
        assert result["output"] == "succeeded"


async def test_auto_wait_reports_only_current_lead_progress(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    milestone = {"phase": "test", "summary": "x" * 1000, "artifacts": ["private"]}
    monkeypatch.setattr(WorkerSidecar, "latest_milestone", Mock(return_value=milestone))
    async with client_after_startup() as client:
        start = await _start(client, swarm, "boss-guided")
        await _until((swarm / "ready").exists)
        args = dict(detail="auto", ids=[start["invocation_id"]])
        with monkeypatch.context() as clock:
            clock.setattr("agentnave.mcp_tasks._wait_window", Mock(return_value=0.05))
            [waiting] = (await _call(client, "wait", **args, wait_seconds=270))["updates"]
        assert waiting["reason"] == "wait_elapsed" and waiting["swarm_role"] == "sub_boss"
        assert waiting["swarm"] == {"phase": "waiting_children", "child_counts": {"running": 1}}
        assert "activity" not in waiting and "progress_heads" not in waiting
        assert waiting["latest_milestone"] == {"phase": "test", "summary": "x" * 240}
        [quiet] = (await _call(client, "wait", **args, wait_seconds=0, include_output=False))[
            "updates"
        ]
        assert quiet["swarm"] == waiting["swarm"] and "latest_milestone" not in quiet
        (swarm / "finish-child").touch()
        [done] = (await _call(client, "wait", **args))["updates"]
        assert done["status"] == "succeeded"
        assert "swarm" not in done and "latest_milestone" not in done

        await _start(client, swarm, "lead-resumable")
        await _until((swarm / "lead-ready").exists)
        [active] = (await _call(client, "wait", detail="auto", wait_seconds=0))["updates"]
        assert active["swarm"] == {"phase": "running"} and active["activity"]
        (swarm / "lead-finish").touch()
        assert (await _call(client, "wait"))["all_finished"]


async def test_guidance_can_wake_lead_before_child_finishes(swarm: Path) -> None:
    _limit(2)
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-guided", manager_session_id="test-chat")
        await _until((swarm / "ready").exists)
        handle = start["invocation_id"]
        await _call(
            client,
            "send_to_agent",
            invocation_id=handle,
            manager_session_id="test-chat",
            mode="steer",
            fallback="queue",
            message="release the child",
        )
        # Only the guided turn can release this child.
        result = await _result(client, handle)
        assert json.loads(result["output"])["events"][0]["output"] == "guided child"
        first, guided, final = _saved_turns(start["conversation_id"])
        assert guided.output == "guided" and "release the child" in guided.prompt
        assert "release the child" not in final.prompt
        assert first.session_id == guided.session_id == final.session_id


async def test_host_closing_marks_a_sleeping_lead_and_its_child(swarm: Path) -> None:
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-guided", manager_session_id="owner")
        await _until((swarm / "ready").exists)
    first, ending = _saved_turns(start["conversation_id"])
    assert first.status == "succeeded"
    assert ending.status == "cancelled" and (ending.error or "").startswith("host_closed: ")
    assert ending.session_id == first.session_id is not None
    db = Database(Path(os.environ["AGENTNAVE_DATA_DIR"]))
    try:
        states = [db.load(row.id)[0] for row in db.summaries()]
    finally:
        db.close()
    [child] = [s.tasks[-1] for s in states if s.tasks[-1].swarm_role == "worker"]
    assert child.status == "cancelled" and (child.error or "").startswith("host_closed: ")


async def test_host_closing_before_a_lead_sleeps_does_not_report_it_done(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn_complete = SwarmCoordinator.turn_complete
    closing: list[asyncio.Task[None]] = []

    async def host_closes_first(
        self: SwarmCoordinator, handle: str, result: InvocationResult
    ) -> TurnContinuation | None:
        cancel = self.manager.cancel_event_of(handle)
        assert cancel is not None
        closing.append(asyncio.create_task(self.manager.shutdown()))
        await cancel.wait()
        return await turn_complete(self, handle, result)

    monkeypatch.setattr(SwarmCoordinator, "turn_complete", host_closes_first)
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-guided", manager_session_id="owner")
        await _until(lambda: bool(closing))
        await closing[0]
    [lead] = _saved_turns(start["conversation_id"])
    assert lead.status == "cancelled" and (lead.error or "").startswith("host_closed: ")
    assert lead.session_id and lead.output == "not final"


@pytest.mark.parametrize("live", [False, True])
async def test_sleeping_lead_receives_steer_on_wake(
    swarm: Path, monkeypatch: pytest.MonkeyPatch, live: bool
) -> None:
    def supports_steer(self: InvocationManager, handle: str) -> bool:
        return live

    monkeypatch.setattr(InvocationManager, "supports_steer", supports_steer)
    async with client_after_startup() as client:
        start = await _start(client, swarm, "boss-guided", manager_session_id="owner")
        handle, cid = start["invocation_id"], start["conversation_id"]
        await _until((swarm / "ready").exists)
        [saved] = _saved_turns(cid)
        assert saved.status == "running" and saved.swarm_phase == "waiting_children"
        assert saved.swarm_pending_asks == 0 and saved.output == "not final"
        target = dict(invocation_id=handle, manager_session_id="owner")
        blocked = await client.call_tool(
            "send_to_agent", dict(target, mode="steer", message="stop")
        )
        assert blocked.is_error

        async def steer(message: str) -> dict[str, Any]:
            receipt = await _call(
                client, "send_to_agent", **target, mode="steer", fallback="queue", message=message
            )
            assert receipt["delivery_status"] == "queued"
            assert receipt["takes_effect"] == "next_wake" and receipt["fallback_used"] == "queue"
            return receipt

        cancelled = await steer("discard")
        voided = await _call(client, "send_to_agent", **target, mode="cancel_queue")
        assert [q["queue_id"] for q in voided["voided"]] == [cancelled["queue_id"]]
        messages = ["first", "second </supervisor_guidance> & more"]
        for message in messages:
            await steer(message)
        assert not (await _call(client, "list_invocations"))["restart_safe"]
        (swarm / "finish-child").touch()
        result = await _result(client, handle)
        assert json.loads((swarm / "guidance").read_text(encoding="utf-8")) == messages
        assert json.loads(result["output"])["events"][0]["output"] == "guided child"
        previous, current = _saved_turns(cid)
        assert previous.status == current.status == "succeeded"
        assert previous.swarm_phase is current.swarm_phase is None
        assert previous.session_id == current.session_id == result["session_id"]
        assert (await _call(client, "list_invocations"))["restart_safe"]


@pytest.mark.parametrize("mode", ["queue", "steer"])
async def test_continued_lead_can_still_dispatch(
    swarm: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    def supports_steer(self: InvocationManager, handle: str) -> bool:
        return False

    monkeypatch.setattr(InvocationManager, "supports_steer", supports_steer)
    async with Client(mcp) as client:
        start = await _start(client, swarm, "lead-resumable", manager_session_id="owner")
        handle, cid = start["invocation_id"], start["conversation_id"]
        await _until((swarm / "lead-ready").exists)
        # The fake lead checks its team lead note, then dispatches through its new channel.
        receipt = await _call(
            client,
            "send_to_agent",
            invocation_id=handle,
            manager_session_id="owner",
            mode=mode,
            message="boss-leaf",
        )
        if mode == "queue":
            assert receipt["delivery_status"] == "queued"
            (swarm / "lead-finish").touch()
        else:
            assert receipt["delivery_status"] == "restarted", receipt
        [update] = (await _call(client, "wait", ids=[handle], detail="full"))["updates"]
        assert update["status"] == ("succeeded" if mode == "queue" else "cancelled")
        following = update["queued_continuation"]["next_invocation_id"]
        result = await _result(client, following)
        assert json.loads(result["output"])["events"][0]["output"] == "leaf"
        [child] = result["swarm"]["children"]
        assert child["status"] == "succeeded"
        first, *turns = _saved_turns(cid)
        assert first.invocation_id == handle and len(turns) == 2
        for turn in turns:
            assert turn.swarm_role == "sub_boss" and turn.delegation_depth == 1
            assert turn.invocation_id == turn.root_invocation_id == following
            assert turn.access == "read"
        await _assert_all_released(client)


@pytest.mark.parametrize("failure", [OSError("no channel"), asyncio.CancelledError()])
async def test_queued_lead_leaves_no_group_when_its_channel_fails(
    swarm: Path, monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    coordinators: list[SwarmCoordinator] = []
    init = SwarmCoordinator.__init__

    def remember(self: SwarmCoordinator, conversations: Any) -> None:
        init(self, conversations)
        coordinators.append(self)

    async def fail(*args: Any, **kwargs: Any) -> dict[str, str]:
        raise failure

    monkeypatch.setattr(SwarmCoordinator, "__init__", remember)
    async with Client(mcp) as client:
        start = await _start(client, swarm, "lead-hold", manager_session_id="owner")
        await _until((swarm / "lead-ready").exists)
        await _call(
            client,
            "send_to_agent",
            invocation_id=start["invocation_id"],
            manager_session_id="owner",
            mode="queue",
            message="lead-only",
        )
        monkeypatch.setattr(WorkerSidecar, "register", fail)
        (swarm / "lead-finish").touch()
        result = await _result(client, start["invocation_id"])
        assert "queued_continuation" not in result
        [coordinator] = coordinators
        assert coordinator.restart_safe() and not coordinator.groups
        await _assert_all_released(client)


async def test_queued_turn_saves_the_same_choices_as_the_first(swarm: Path) -> None:
    """Whatever the first dispatch chose must survive on the queued turn's record: a later resume
    reads it from there. Add a field below only when it belongs to one turn."""
    of_one_turn = {"id", "prompt", "time", "elapsed_ms", "output"}
    of_one_turn |= {"invocation_id", "root_invocation_id", "session_id"}
    named = {"model": "opus", "effort": "high"}  # the seat itself runs sonnet
    async with Client(mcp) as client:
        start = await _call(
            client,
            "start_agent",
            cwd=str(swarm),
            manager_session_id="owner",
            manager_model="supervisor-model",
            tasks=[_task("lead-resumable", role="lead", provider_options=named)],
        )
        await _until((swarm / "lead-ready").exists)
        await _call(
            client,
            "send_to_agent",
            invocation_id=start["invocation_id"],
            manager_session_id="owner",
            mode="queue",
            message="lead-only",
        )
        (swarm / "lead-finish").touch()
        ended = await _result(client, start["invocation_id"])
        queued = await _result(client, ended["queued_continuation"]["next_invocation_id"])
        first, second = (
            turn.model_dump(exclude=of_one_turn) for turn in _saved_turns(start["conversation_id"])
        )
        assert first["explicit_model"] and first["manager_model"] == "supervisor-model"
        assert second == first

        resumed = await _call(
            client,
            "start_agent",
            manager_session_id="owner",
            tasks=[
                {
                    "prompt": "lead-only",
                    "session_id": queued["session_id"],
                    "swarm_role": "sub_boss",
                }
            ],
        )
        await _result(client, resumed["invocation_id"])
        last = _saved_turns(start["conversation_id"])[-1]
        assert (last.model, last.effort) == ("opus", "high")


async def test_queued_lead_turn_is_voided_after_swarm_is_switched_off(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    async with Client(mcp) as client:
        start = await _start(client, swarm, "lead-resumable", manager_session_id="owner")
        await _until((swarm / "lead-ready").exists)
        await _call(
            client,
            "send_to_agent",
            invocation_id=start["invocation_id"],
            manager_session_id="owner",
            mode="queue",
            message="boss-leaf",
        )
        (root / "orchestration.json").write_text('{"version":1,"preset":"off"}')
        (swarm / "lead-finish").touch()
        result = await _result(client, start["invocation_id"])
        assert "queued_continuation" not in result
        [voided] = result["voided_queue"]
        assert "sub_boss" in voided["reason"]
        assert len(_saved_turns(start["conversation_id"])) == 1
        await _assert_all_released(client)


async def test_low_capacity_question_and_resume(swarm: Path) -> None:
    async with client_after_startup() as client:
        start = await _start(client, swarm, "boss-ask", role="组长", manager_session_id="test-chat")
        handle = start["invocation_id"]
        waiting = await _call(client, "wait")
        assert not waiting["all_finished"], waiting
        update = waiting["updates"][0]
        assert update["invocation_id"] == handle and update["status"] == "running"
        assert update["reason"] == "worker_ask_pending"
        assert update["worker_asks"][0]["question"] == "Escalated?"
        assert not (await _call(client, "list_invocations"))["restart_safe"]
        receipt = await _call(
            client,
            "send_to_agent",
            mode="reply",
            invocation_id=handle,
            ask_id=update["worker_asks"][0]["ask_id"],
            message="blue",
            manager_session_id="test-chat",
        )
        assert receipt["delivery_status"] == "replied"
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
        folder = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "timelines" / start["conversation_id"]
        for index, turn in enumerate(_saved_turns(start["conversation_id"]), 1):
            events = [
                json.loads(line) for line in (folder / f"{turn.id}.jsonl").read_bytes().splitlines()
            ]
            assert all(e["task_id"] == turn.id and e["turn_index"] == index for e in events)
            phases = [e["data"]["phase"] for e in events if e["kind"] == "phase"]
            assert phases[-1] == "finished"
            assert ("processing_updates" in phases) == (index > 1)
            assert ("waiting_children" in phases) == (index < 3)
        assert (await _call(client, "wait", wait_seconds=0))["all_finished"]
        listed = await _call(client, "list_invocations")
        assert all(t["result_read"] for t in listed["invocations"])
        assert listed["restart_safe"], listed


async def test_read_lead_keeps_git_warning_across_child_wait(swarm: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=swarm, check=True)
    async with Client(mcp) as client:
        start = await _start(client, swarm, "dirty-lead")
        result = await _result(client, start["invocation_id"])
        assert result["swarm"]["children"][0]["status"] == "succeeded"
        assert "'first-turn'" in str(result.get("warnings"))


async def test_group_end_drops_worker_lineage(swarm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    coordinators: list[SwarmCoordinator] = []
    init = SwarmCoordinator.__init__

    def capture(self: SwarmCoordinator, conversations: Any) -> None:
        init(self, conversations)
        coordinators.append(self)

    monkeypatch.setattr(SwarmCoordinator, "__init__", capture)
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-ok", manager_session_id="test-chat")
        handle = start["invocation_id"]
        result = await _result(client, handle)
        child = result["swarm"]["children"][0]
        assert child["status"] == "succeeded"
        assert "parent_invocation_id" not in child
        (coordinator,) = coordinators
        assert not coordinator.is_child(child["invocation_id"])
        assert not coordinator.parents and not coordinator.groups
        assert coordinator.finished[handle]["children"] == result["swarm"]["children"]
        assert coordinator.finished[handle]["phase"] == "finished"
        # The sub-boss received the worker's result, so it must stay out of the top inbox.
        inbox = await _call(client, "wait", wait_seconds=0, manager_session_id="test-chat")
        assert inbox["all_finished"] and not inbox["updates"], inbox


def _held_slots() -> int:
    slots = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "account-slots" / "claude"
    return sum(path.name != "gate.lock" for path in slots.glob("*/*.lock"))


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(15):
        while not condition():
            await asyncio.sleep(0.02)


def _child_task(child: dict[str, Any]) -> TaskRecord:
    """The saved record, whose prompt audit no public view shows."""
    database = Database(Path(os.environ["AGENTNAVE_DATA_DIR"]))
    try:
        state, _ = database.load(child["conversation_id"])
    finally:
        database.close()
    [task] = state.tasks  # one answered run, never settled or started twice
    return task


async def _assert_all_released(client: Client) -> None:
    listed = await _call(client, "list_invocations")
    assert listed["restart_safe"], listed
    assert all(item["result_read"] for item in listed["invocations"])
    assert _held_slots() == 0


@pytest.mark.parametrize(
    "max_running,account", [(1, 1), (1, 4), (4, 1)], ids=["both", "max_running", "account"]
)
@pytest.mark.parametrize("kind", ["permission", "question"])
async def test_native_prompt_yields_the_only_slot_and_resumes(
    swarm: Path, native_prompts: None, max_running: int, account: int, kind: str
) -> None:
    _limit(max_running, account)
    async with client_after_startup() as client:
        start = await _start(client, swarm, f"boss-native-{kind}")
        result = await _result(client, start["invocation_id"])
        [event] = json.loads(result["output"])["events"]
        assert event["event"] == "child_result" and event["status"] == "succeeded", event
        output = json.loads(event["output"])
        if kind == "permission":
            assert output["answer"]["decision"] == "deny"
            assert output["answer"]["message"] == "not now"
        else:
            assert output["answer"]["answers"] == {"Which?": "B"}
        # The parent's turn ran while the worker waited, and the worker holds a slot again
        # before it reads its answer.
        assert json.loads((swarm / "parent-slots").read_text(encoding="utf-8")) == 1
        assert output["slots"] == 1

        [child] = result["swarm"]["children"]
        task = _child_task(child)
        assert task.session_id == event["session_id"] and task.status == "succeeded"
        [prompt] = task.prompts
        assert prompt["status"] == "answered"
        assert cast(dict[str, Any], prompt["answer"])["actor"] == "boss"
        parent = await _call(client, "read_conversation", conversation_id=start["conversation_id"])
        assert [t.get("turn_index", 1) for t in parent["tasks"]] == [1, 2, 3]
        assert {t["session_id"] for t in parent["tasks"]} == {result["session_id"]}
        assert (await _call(client, "wait", wait_seconds=0))["all_finished"]
        await _assert_all_released(client)


async def test_only_the_top_boss_can_allow_a_worker_permission(
    swarm: Path, native_prompts: None
) -> None:
    async with client_after_startup() as client:
        start = await _start(
            client, swarm, "boss-native-escalate", manager_session_id="prompt-chat"
        )
        waiting = await _call(client, "wait", manager_session_id="prompt-chat")
        [update] = waiting["updates"]
        assert update["invocation_id"] == start["invocation_id"], update
        assert update["reason"] == "worker_ask_pending", update
        [ask] = update["worker_asks"]
        handle, prompt_id = ask["question"].split()
        await _call(
            client,
            "answer_prompt",
            invocation_id=handle,
            prompt_id=prompt_id,
            decision="allow",
            manager_session_id="prompt-chat",
        )
        await _call(
            client,
            "send_to_agent",
            mode="reply",
            invocation_id=start["invocation_id"],
            ask_id=ask["ask_id"],
            message="allowed",
            manager_session_id="prompt-chat",
        )
        result = await _result(client, start["invocation_id"])
        [event] = json.loads(result["output"])["events"]
        assert json.loads(event["output"])["answer"]["decision"] == "allow"
        await _assert_all_released(client)


async def test_sub_boss_cancels_a_worker_waiting_on_a_prompt(
    swarm: Path, native_prompts: None
) -> None:
    async with client_after_startup() as client:
        start = await _start(client, swarm, "boss-native-cancel")
        result = await _result(client, start["invocation_id"])
        [event] = json.loads(result["output"])["events"]
        assert event["event"] == "child_result" and event["status"] == "cancelled"
        [child] = result["swarm"]["children"]
        [prompt] = _child_task(child).prompts
        answer = cast(dict[str, Any], prompt["answer"])
        assert answer["decision"] == "deny" and answer["actor"] == "service_cancel"
        await _assert_all_released(client)


async def test_cancelling_the_group_closes_a_pending_prompt(
    swarm: Path, native_prompts: None
) -> None:
    async with client_after_startup() as client:
        start = await _start(client, swarm, "boss-native-hold")
        await _until((swarm / "parent-holds").is_file)
        result = await _call(client, "cancel", id=start["invocation_id"])
        assert result["invocation"]["status"] == "cancelled"
        [child] = result["invocation"]["swarm"]["children"]
        assert child["status"] == "cancelled"
        [prompt] = _child_task(child).prompts
        assert cast(dict[str, Any], prompt["answer"])["actor"] == "service_cancel"
        await _assert_all_released(client)


@pytest.mark.parametrize("mode", ["closed", "ignored", "ignored-ask"])
async def test_prompt_closed_by_the_cli_takes_the_slot_back(
    swarm: Path, native_prompts: None, mode: str
) -> None:
    """The parent's answer comes too late (closed) or never (ignored): the group goes on and
    the worker is counted again."""
    async with client_after_startup() as client:
        start = await _start(client, swarm, f"boss-native-{mode}")
        await _until((swarm / "parent-answered").is_file)
        [before] = (await _call(client, "wait", wait_seconds=0, detail="full"))["updates"]
        [child] = before["swarm"]["children"]
        (swarm / "close-prompt").touch()
        await _until(lambda: _child_task(child).prompts[0]["status"] == "closed")
        assert _held_slots() == 1  # still the parent's
        (swarm / "parent-ends").touch()
        async with asyncio.timeout(15):
            while True:
                [now] = (await _call(client, "wait", wait_seconds=0, detail="full"))["updates"]
                if now["swarm"]["phase"] == "waiting_children" and _held_slots() == 1:
                    break
                await asyncio.sleep(0.02)
        if mode == "ignored-ask":
            assert _saved_turns(start["conversation_id"])[-1].swarm_pending_asks == 1
        (swarm / "finish").touch()
        result = await _result(client, start["invocation_id"])
        [event] = json.loads(result["output"])["events"]
        assert event["status"] == "succeeded" and event["output"] == "closed"
        await _assert_all_released(client)


async def test_group_dispatch_requires_role_and_projects_it_to_office(swarm: Path) -> None:
    async with Client(mcp) as client:
        start = await _start(client, swarm, "check-names")
        result = await _result(client, start["invocation_id"])
        [child] = result["swarm"]["children"]
        assert child["status"] == "succeeded"
        assert _child_task(child).role == "check docs"
        with sqlite3.connect(Path(os.environ["AGENTNAVE_DATA_DIR"]) / "agentnave.db") as db:
            (body,) = db.execute(
                "SELECT body FROM views WHERE conversation_id = ?", (child["conversation_id"],)
            ).fetchone()
        [desk] = json.loads(body)["director"]["tasks"]
        assert desk["role"] == "check docs" and desk["seat"] == "worker-easy"
        assert desk["swarm_role"] == "worker" and desk["access"] == "read"


async def test_rework_group_boundary_and_role_exit(swarm: Path) -> None:
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-first")
        result = await _result(client, start["invocation_id"])
        first, again = result["swarm"]["children"]
        assert first["session_id"] == again["session_id"]
        assert first["conversation_id"] == again["conversation_id"]
        assert [t.role for t in _saved_turns(first["conversation_id"])] == ["verify work"] * 2
        assert "dispatched_by" not in first and "dispatched_by_invocation_id" not in first
        assert json.loads(result["output"])["events"][0]["output"] == "again"
        child_history = await _call(
            client, "read_conversation", conversation_id=first["conversation_id"]
        )
        assert all(
            task["dispatched_by"] == "coordinate checks"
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
        resumed = await _start(
            client,
            swarm,
            "resume " + session,
            session_id=result["session_id"],
            swarm_role=None,
        )
        received = await _result(client, resumed["invocation_id"])
        assert received["swarm"]["children"][0]["session_id"] == session
        inherited_history = await _call(
            client, "read_conversation", conversation_id=resumed["conversation_id"]
        )
        assert inherited_history["tasks"][-1].get("swarm_role") == "sub_boss"
        ordinary = await _start(
            client,
            swarm,
            "plain sub_boss",
            session_id=result["session_id"],
            swarm_role="worker",
            enable_worker_channel=True,
        )
        final = await _result(client, ordinary["invocation_id"])
        assert final["output"] == "ordinary" and "swarm" not in final
        ordinary_history = await _call(
            client, "read_conversation", conversation_id=ordinary["conversation_id"]
        )
        assert ordinary_history["tasks"][-1].get("swarm_role") is None
        assert "dispatched_by" not in ordinary_history["tasks"][-1]


async def test_resumed_sub_boss_rechecks_gates_when_inheriting_role(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    async with Client(mcp) as client:
        first = await _call(
            client,
            "start_agent",
            tasks=[
                {
                    "prompt": "lead-only",
                    "provider": "claude",
                    "role": "直派组长",
                    "access": "write",
                    "swarm_role": "sub_boss",
                }
            ],
            cwd=str(swarm),
            manager_session_id="swarm-gate",
        )
        first_res = await _result(client, first["invocation_id"])
        session_id = first_res["session_id"]
        assert session_id

        # Omitting swarm_role inherits sub_boss and still requires access when no seat supplies one.
        missing_access = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"prompt": "lead-only", "session_id": session_id}],
                "manager_session_id": "swarm-gate",
            },
        )
        assert missing_access.is_error and "sub_boss requires read or write access" in str(
            missing_access.content
        )

        # Turning orchestration off blocks inherited sub_boss, while explicit worker downgrades cleanly.
        orch_path = root / "orchestration.json"
        saved_orch = orch_path.read_text(encoding="utf-8")
        orch_path.write_text(json.dumps({"version": 1, "preset": "off"}), encoding="utf-8")
        try:
            blocked = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"prompt": "lead-only", "session_id": session_id, "access": "write"}],
                    "manager_session_id": "swarm-gate",
                },
            )
            assert blocked.is_error and "sub_boss requires active non-T3 dispatch" in str(
                blocked.content
            )

            downgraded = await _call(
                client,
                "start_agent",
                tasks=[
                    {
                        "prompt": "plain downgrade",
                        "session_id": session_id,
                        "access": "write",
                        "swarm_role": "worker",
                        "enable_worker_channel": True,
                    }
                ],
                manager_session_id="swarm-gate",
            )
            final = await _result(client, downgraded["invocation_id"])
            assert final["output"] == "ordinary" and "swarm" not in final
        finally:
            orch_path.write_text(saved_orch, encoding="utf-8")

        # A read-only sub_boss on a writable seat keeps read-only when access is omitted on resume (V3).
        ro_lead = await _call(
            client,
            "start_agent",
            tasks=[
                {
                    "prompt": "lead-only",
                    "seat": "worker-easy",
                    "role": "只读组长",
                    "access": "read",
                    "swarm_role": "sub_boss",
                }
            ],
            cwd=str(swarm),
            manager_session_id="swarm-gate-ro",
        )
        ro_res = await _result(client, ro_lead["invocation_id"])
        ro_resumed = await _call(
            client,
            "start_agent",
            tasks=[{"prompt": "lead-only", "session_id": ro_res["session_id"]}],
            manager_session_id="swarm-gate-ro",
        )
        assert ro_resumed["access"] == "read"
        assert "access (kept read-only sub_boss)" in ro_resumed.get("defaults_applied", [])
        await _result(client, ro_resumed["invocation_id"])

        # Explicit downgrade to worker with omitted access also keeps read-only (V3).
        ro_downgraded = await _call(
            client,
            "start_agent",
            tasks=[
                {
                    "prompt": "plain downgrade",
                    "session_id": ro_res["session_id"],
                    "swarm_role": "worker",
                    "enable_worker_channel": True,
                }
            ],
            manager_session_id="swarm-gate-ro",
        )
        assert ro_downgraded["access"] == "read"
        assert "access (kept read-only sub_boss)" in ro_downgraded.get("defaults_applied", [])
        await _result(client, ro_downgraded["invocation_id"])


async def test_cancel_tree_and_reuse_account(swarm: Path) -> None:
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-slow")
        async with asyncio.timeout(15):
            while not (swarm / "ready").is_file():
                await asyncio.sleep(0.05)
        snapshot = await _call(client, "wait", wait_seconds=0, detail="full")
        assert len(snapshot["updates"]) == 1
        group = snapshot["updates"][0]["swarm"]
        assert group["phase"] == "waiting_children"
        assert [c["status"] for c in group["children"]] == ["running", "queued_for_launch"]
        result = await _call(client, "cancel", id=start["invocation_id"])
        assert result["invocation"]["status"] == "cancelled"
        assert not (swarm / "unexpected").exists()
        folder = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "timelines" / start["conversation_id"]
        executed, closing = _saved_turns(start["conversation_id"])
        assert executed.status == "succeeded" and executed.swarm_phase is None
        assert closing.prompt == "" and closing.status == "cancelled"
        assert [p.stem for p in folder.glob("*.jsonl")] == [executed.id]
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


async def test_auto_leader_uses_hard_but_leaf_still_scores(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    doc = json.loads(file.read_text(encoding="utf-8"))
    easy = doc["seats"][0]
    doc["seats"].append({**easy, "id": "worker-hard", "difficulty": "hard"})
    file.write_text(json.dumps({**doc, "picker": "decision"}))

    class Decider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            assert set(request.questions) == {"difficulty"}
            assert isinstance(request.input, str) and "leaf" in request.input
            return {"difficulty": ScoreAnswer(0)}

    monkeypatch.setattr(decision_engine, "client_for_config", Mock(return_value=Decider()))
    async with Client(mcp) as client:
        start = await _start(client, swarm, "lead-auto", seat="auto")
        assert start["recommendation"]["seat"] == "worker-hard"
        assert not start["recommendation"]["decision_model_called"]
        result = await _result(client, start["invocation_id"])
        assert result["swarm"]["children"][0]["seat"] == "worker-easy"


async def test_auto_leader_skips_blocked_hard_tier_and_records_only_eligible_directions(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    file = root / "seats.json"
    doc = json.loads(file.read_text(encoding="utf-8"))
    easy = doc["seats"][0]
    doc["seats"].extend(
        [
            {**easy, "id": "worker-medium", "difficulty": "medium", "model": "sonnet-medium"},
            {
                **easy,
                "id": "worker-hard",
                "difficulty": "hard",
                "model": "opus",
                "fallbacks": [{"provider": "claude", "model": "opus-backup"}],
            },
            {
                "id": "image-generator",
                "kind": "image",
                "role": "生图",
                "description": "生成图片",
                "access": "write",
                "provider": "claude",
                "model": "image",
            },
        ]
    )
    file.write_text(json.dumps({**doc, "picker": "decision"}))
    for model in ("opus", "opus-backup"):
        provider_health.record(root, "claude", "auth", model)
    monkeypatch.setattr(
        decision_engine,
        "client_for_config",
        Mock(side_effect=AssertionError("unexpected decision")),
    )

    async with Client(mcp) as client:
        start = await _start(client, swarm, "lead-only", seat="auto", access="write")
        await _result(client, start["invocation_id"])
    recommendation = start["recommendation"]
    assert recommendation["seat"] == "worker-medium" and start["model"] == "sonnet-medium"
    assert "No usable hard seat" in recommendation["note"] and "medium" in recommendation["note"]
    [pick] = [
        json.loads(line)
        for path in (root / "seat-picks").glob("*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert pick["picked"] == "worker-medium" and pick["decider"] is None
    seats = {seat["id"]: seat["candidates"] for seat in pick["seats"]}
    assert set(seats) == {"worker-easy", "worker-medium", "worker-hard"}
    assert [(c["model"], c["status"], c["by"]) for c in seats["worker-hard"]] == [
        ("opus", "skipped", "cooldown"),
        ("opus-backup", "skipped", "cooldown"),
    ]
    assert [c["status"] for c in seats["worker-medium"]] == ["first"]
    assert [c["status"] for c in seats["worker-easy"]] == ["backup"]


@pytest.mark.parametrize("access", ["read", "write"])
async def test_leader_general_group_follows_enablement(
    swarm: Path, monkeypatch: pytest.MonkeyPatch, access: str
) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    doc = json.loads(file.read_text())
    base = {**doc["seats"][0], "difficulty": "medium"}
    worker = {**base, "id": "worker-medium"}
    explorer = {
        **base,
        "id": "explorer-medium",
        "kind": "explorer",
        "role": "探索",
        "access": "read",
    }
    doc.update(picker="decision", enabled_roles=["worker", "explorer"], seats=[worker, explorer])
    file.write_text(json.dumps(doc))
    monkeypatch.setattr(
        decision_engine,
        "client_for_config",
        Mock(side_effect=AssertionError("unexpected decision")),
    )
    args = dict(task="investigate", access=access, swarm_role="sub_boss")
    async with Client(mcp) as client:
        result = await _call(client, "recommend_seat", **args)
        assert result["seat"] == "worker-medium"
        started = await _start(client, swarm, "lead-only", seat="auto", access=access)
        assert started["recommendation"]["seat"] == "worker-medium"
        await _result(client, started["invocation_id"])
        assert _saved_turns(started["conversation_id"])[-1].access == access
        worker.update(model="blocked")
        provider_health.record(file.parent, "claude", "auth", "blocked")
        file.write_text(json.dumps(doc))
        blocked = await client.call_tool("recommend_seat", args)
        assert blocked.is_error and "no_candidates" in str(blocked.content)
        doc["seats"] = [explorer]
        file.write_text(json.dumps(doc))
        empty = await client.call_tool("recommend_seat", args)
        assert empty.is_error and "no_candidates" in str(empty.content)
        doc["enabled_roles"] = ["explorer"]
        file.write_text(json.dumps(doc))
        fallback = await _call(client, "recommend_seat", **args)
        assert fallback["seat"] == "explorer-medium" and "disabled" in fallback["note"]


async def test_leader_custom_requires_match_when_worker_unavailable(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    doc = json.loads(file.read_text())
    base = {**doc["seats"][0], "difficulty": "medium"}
    doc.update(
        picker="decision",
        enabled_roles=["worker", "explorer"],
        seats=[
            {**base, "kind": "custom", "role": "art", "id": "art"},
            {**base, "kind": "explorer", "role": "探索", "id": "explorer-medium", "access": "read"},
            {**base, "id": "worker-medium", "model": "blocked"},
        ],
    )
    file.write_text(json.dumps(doc))
    provider_health.record(file.parent, "claude", "auth", "blocked")

    class Decider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            assert isinstance(request.input, str)
            choice = request.questions["role"]
            assert isinstance(choice, Choice) and set(choice.options) == {
                "custom:art",
                "none:no_match",
            }
            return {
                "role": ChoiceAnswer("custom:art" if "draw" in request.input else "none:no_match")
            }

    monkeypatch.setattr(decision_engine, "client_for_config", Mock(return_value=Decider()))
    async with Client(mcp) as client:
        args = dict(access="read", swarm_role="sub_boss")
        assert (await _call(client, "recommend_seat", task="draw", **args))["seat"] == "art"
        blocked = await client.call_tool("recommend_seat", dict(task="inspect", **args))
        assert blocked.is_error and "no_candidates" in str(blocked.content)


async def test_leader_custom_fallback_keeps_general_direction(swarm: Path) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    doc = json.loads(file.read_text())
    base = {**doc["seats"][0], "difficulty": "medium"}
    doc.update(
        enabled_roles=["worker", "explorer"],
        seats=[
            {**base, "kind": "custom", "role": "art", "id": "art", "model": "blocked"},
            {**base, "kind": "explorer", "role": "探索", "id": "explorer-medium", "access": "read"},
            {**base, "id": "worker-medium"},
        ],
    )
    file.write_text(json.dumps(doc))
    provider_health.record(file.parent, "claude", "auth", "blocked")
    async with Client(mcp) as client:
        for disabled in (False, True):
            if disabled:
                doc["enabled_roles"] = ["explorer"]
                file.write_text(json.dumps(doc))
            start = await _start(client, swarm, "lead-only", seat="art", access="read")
            fallback = start["seat_fallback"]
            assert fallback["fallback_seat"] == ("explorer-medium" if disabled else "worker-medium")
            if disabled:
                assert "disabled" in fallback["note"]
            await _result(client, start["invocation_id"])


async def test_auto_leader_mixed_batch_keeps_specialty_and_worker_grading(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    doc = json.loads(file.read_text(encoding="utf-8"))
    easy = doc["seats"][0]
    doc["enabled_roles"].append("explorer")
    doc["seats"].extend(
        [
            {
                **easy,
                "id": "explorer-medium",
                "kind": "explorer",
                "role": "探索",
                "access": "read",
                "difficulty": "medium",
            },
            {**easy, "id": "worker-hard", "difficulty": "hard", "model": "opus"},
            {**easy, "id": "art", "kind": "custom", "role": "art", "difficulty": "medium"},
        ]
    )
    file.write_text(json.dumps({**doc, "picker": "decision"}))

    class Decider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            assert set(request.questions) == {"role2", "role3", "difficulty3"}
            lead, worker = request.questions["role2"], request.questions["role3"]
            assert isinstance(lead, Choice) and isinstance(worker, Choice)
            assert "general:explorer" not in lead.options and "team lead" in lead.instructions
            assert "general:explorer" in worker.options
            return {
                "role2": ChoiceAnswer("custom:art"),
                "role3": ChoiceAnswer("general:worker"),
                "difficulty3": ScoreAnswer(0),
            }

    monkeypatch.setattr(decision_engine, "client_for_config", Mock(return_value=Decider()))
    _limit(3)
    async with Client(mcp) as client:
        batch = await _call(
            client,
            "start_agent",
            cwd=str(swarm),
            tasks=[
                _task("lead-only named"),
                _task("lead-only art", seat="auto"),
                _task("edit", seat="auto", swarm_role="worker"),
            ],
        )
        named, lead, worker = batch["results"]
        assert named["model"] == "sonnet" and "recommendation" not in named
        assert lead["recommendation"]["seat"] == "art"
        assert (
            "medium" in lead["recommendation"]["note"] and "hard" in lead["recommendation"]["note"]
        )
        assert worker["recommendation"]["seat"] == "worker-easy"
        for receipt in (named, lead, worker):
            handle = receipt["invocation_id"]
            result = await _result(client, handle)
            assert result["invocation_id"] == handle


async def test_a_worker_of_a_fast_seat_runs_and_resumes_fast(swarm: Path) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    doc = json.loads(file.read_text(encoding="utf-8"))
    doc["seats"][0].update(model="claude-opus-5-5", fast=True)
    file.write_text(json.dumps(doc))
    async with Client(mcp) as client:
        start = await _start(client, swarm, "boss-first")
        assert start["fast"] is True
        children = (await _result(client, start["invocation_id"]))["swarm"]["children"]
    assert [child["fast"] for child in children] == [True, True]
    # The worker, and its resume by session id, both keep the seat's speed.
    [saved] = {child["conversation_id"] for child in children}
    assert [task.fast for task in _saved_turns(saved)] == [True, True]


async def test_auto_decision_single_ordinary_seat(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    doc = json.loads(file.read_text(encoding="utf-8"))
    file.write_text(json.dumps({**doc, "picker": "decision"}))
    async with Client(mcp) as client:
        refused = await client.call_tool(
            "start_agent",
            {
                "cwd": str(swarm),
                "tasks": [_task("lead-auto", seat="auto", access="write")],
            },
        )
        assert refused.is_error and "no_candidates" in str(refused.content)
        assert "easy" in str(refused.content)

    # With a single medium seat alongside easy, sub_boss skips the decider and picks medium,
    # while its depth-2 worker still grades across easy and medium.
    easy = doc["seats"][0]
    doc["seats"].append(
        {**easy, "id": "worker-medium", "difficulty": "medium", "model": "sonnet-medium"}
    )
    file.write_text(json.dumps({**doc, "picker": "decision"}))

    class ChildOnlyDecider:
        calls = 0

        def evaluate(self, request: DecisionRequest) -> Answers:
            self.calls += 1
            assert set(request.questions) == {"difficulty"}
            return {"difficulty": ScoreAnswer(0)}

    decider = ChildOnlyDecider()
    monkeypatch.setattr(decision_engine, "client_for_config", Mock(return_value=decider))
    async with Client(mcp) as client:
        start = await _start(client, swarm, "lead-auto", seat="auto", access="write")
        assert start["recommendation"]["seat"] == "worker-medium"
        assert start["model"] == "sonnet-medium"
        assert (
            "medium" in start["recommendation"]["note"]
            and "hard" in start["recommendation"]["note"]
        )
        result = await _result(client, start["invocation_id"])
        assert result["swarm"]["children"][0]["seat"] == "worker-easy"
        assert decider.calls == 1


async def test_auto_leader_selects_medium_or_hard_by_complexity_and_falls_back_both_ways(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    file = root / "seats.json"
    doc = json.loads(file.read_text(encoding="utf-8"))
    easy = doc["seats"][0]
    doc["seats"].extend(
        [
            {**easy, "id": "worker-medium", "difficulty": "medium", "model": "sonnet-medium"},
            {**easy, "id": "worker-hard", "difficulty": "hard", "model": "opus"},
        ]
    )
    file.write_text(json.dumps({**doc, "picker": "decision"}))

    scores = iter([ScoreAnswer(0), ScoreAnswer(1), ScoreAnswer(2)])

    class ComplexityDecider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            assert set(request.questions) == {"difficulty"}
            return {"difficulty": next(scores)}

    monkeypatch.setattr(
        decision_engine, "client_for_config", Mock(return_value=ComplexityDecider())
    )
    async with Client(mcp) as client:
        for expected_seat, expected_model in (
            ("worker-medium", "sonnet-medium"),
            ("worker-medium", "sonnet-medium"),
            ("worker-hard", "opus"),
        ):
            start = await _start(client, swarm, "lead-only", seat="auto", access="write")
            await _result(client, start["invocation_id"])
            rec = start["recommendation"]
            assert rec["seat"] == expected_seat and start["model"] == expected_model
            assert "note" not in rec

    # Medium cooling down -> falls back to hard without calling the decision model.
    provider_health.record(root, "claude", "auth", "sonnet-medium")
    monkeypatch.setattr(
        decision_engine,
        "client_for_config",
        Mock(side_effect=AssertionError("unexpected decision")),
    )
    async with Client(mcp) as client:
        start = await _start(client, swarm, "lead-only", seat="auto", access="write")
        await _result(client, start["invocation_id"])
        rec = start["recommendation"]
        assert rec["seat"] == "worker-hard" and start["model"] == "opus"
        assert "No usable medium seat" in rec["note"] and "hard" in rec["note"]

    # Both medium and hard cooling down -> easy is excluded, returns no_candidates.
    provider_health.record(root, "claude", "auth", "opus")
    async with Client(mcp) as client:
        refused = await client.call_tool(
            "start_agent",
            {
                "cwd": str(swarm),
                "tasks": [_task("lead-only", seat="auto", access="write")],
            },
        )
        assert refused.is_error and "no_candidates" in str(refused.content)


@pytest.mark.parametrize("slot", ["review-main", "review-quick", "review-verify"])
async def test_swarm_reviews_stay_read_only_on_resume(swarm: Path, slot: str) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    main = {
        "provider": "claude",
        "model": "unavailable",
        "fallbacks": [{"provider": "claude", "model": "opus"}],
    }
    (root / "review-slots.json").write_text(
        json.dumps({"version": 1, "local": {"review-main": main}})
    )
    provider_health.record(root, "claude", "auth", "unavailable")
    async with Client(mcp) as client:
        start = await _start(client, swarm, f"review-group {slot}", access="write")
        result = await _result(client, start["invocation_id"])
        first, resumed = result["swarm"]["children"]
        assert first["session_id"] == resumed["session_id"]
        assert [t.role for t in _saved_turns(first["conversation_id"])] == ["check"] * 2
        assert first["seat_fallback"]["position"] == 1
        # The writing lead had no workers, so it wrote the change itself.
        assert first["review_family"]["relation"] == "same"
        assert "review_family" not in resumed
        for child in (first, resumed):
            assert child["access"] == "read" and child["seat"] == slot
            assert child["model"] == "opus" and child["status"] == "succeeded"
            assert child.get("inherited_from") == (None if slot == "review-main" else "review-main")
        assert json.loads(result["output"])["events"][0]["output"] == "again"


async def _review_after_change(
    client: Client, swarm: Path, change: Callable[[], None], reply: str
) -> dict[str, Any]:
    start = await _start(client, swarm, "review-probe", manager_session_id="review-chat")
    handle = start["invocation_id"]
    [update] = (await _call(client, "wait", ids=[handle]))["updates"]
    [ask] = update["worker_asks"]
    assert ask["question"] == "Ready for recheck?"
    change()
    await _call(
        client,
        "send_to_agent",
        mode="reply",
        invocation_id=handle,
        ask_id=ask["ask_id"],
        message=reply,
        manager_session_id="review-chat",
    )
    result = await _result(client, handle)
    assert len(result["swarm"]["children"]) == 1, result["swarm"]["children"]
    return json.loads(result["output"])


@pytest.mark.parametrize("preset", ["off", "meetings"])
async def test_swarm_review_rechecks_host_mode_on_dispatch_and_resume(
    swarm: Path, preset: str
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])

    def switch_mode() -> None:
        (root / "orchestration.json").write_text(json.dumps({"version": 1, "preset": preset}))

    async with client_after_startup() as client:
        results = await _review_after_change(client, swarm, switch_mode, "switched")
        assert results["status"] == "succeeded"
        assert all(not slot["available"] for slot in results["review"].values())
        for action in ("new", "resume"):
            assert not results[action]["ok"]
            assert "not enabled" in results[action]["error"]
        await _assert_all_released(client)


async def test_swarm_running_review_can_be_cancelled_after_switch_off(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    async with client_after_startup() as client:
        start = await _start(client, swarm, "review-slow")
        await _until((swarm / "ready").is_file)
        (root / "orchestration.json").write_text('{"version":1,"preset":"off"}')
        result = await _call(client, "cancel", id=start["invocation_id"])
        [child] = result["invocation"]["swarm"]["children"]
        assert child["seat"] == "review-quick" and child["status"] == "cancelled"
        await _assert_all_released(client)


async def test_swarm_review_resume_cooldown_reports_to_parent(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    reset = datetime.now(UTC) + timedelta(minutes=10)

    def cool_reviewer() -> None:
        provider_health.record(root, "claude", "quota", "opus", reset)

    async with Client(mcp) as client:
        result = await _review_after_change(client, swarm, cool_reviewer, "cooled")
        assert not result["resume"]["ok"]
        error = result["resume"]["error"]
        assert "quota" in error and reset.isoformat().replace("+00:00", "Z") in error
        assert "supervisor" in error
        assert "provider_options" not in error and "another CLI" not in error


async def test_swarm_resume_keeps_the_workers_last_effort(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])

    def write_defaults(efforts: dict[str, str]) -> None:
        clis = {"claude": {"model": None, "effort": None, "efforts": efforts}}
        (root / "cli-defaults.json").write_text(json.dumps({"version": 1, "clis": clis}))

    write_defaults({"opus": "xhigh"})
    async with Client(mcp) as client:
        start = await _start(client, swarm, "review-probe", manager_session_id="review-chat")
        [update] = (await _call(client, "wait", ids=[start["invocation_id"]]))["updates"]
        [ask] = update["worker_asks"]
        write_defaults({})
        await _call(
            client,
            "send_to_agent",
            mode="reply",
            invocation_id=start["invocation_id"],
            ask_id=ask["ask_id"],
            message="blanked",
            manager_session_id="review-chat",
        )
        result = await _result(client, start["invocation_id"])
    [first, again] = result["swarm"]["children"]
    assert first["conversation_id"] == again["conversation_id"]
    efforts = [task.effort for task in _saved_turns(first["conversation_id"])]
    assert efforts == ["xhigh", "xhigh"]


async def test_swarm_frozen_reviewer_is_refused_on_resume_and_when_queued(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import swarm as swarm_module

    root = Path(os.environ["AGENTNAVE_DATA_DIR"])

    def freeze() -> None:
        provider_health.freeze(root, "claude", datetime.now(UTC) + timedelta(minutes=10), "opus")

    async with client_after_startup() as client:
        result = await _review_after_change(client, swarm, freeze, "cooled")
        error = result["resume"]["error"]
        assert "frozen by the user until" in error and "supervisor" in error
        provider_health.unfreeze(root, "claude", "opus")

        # Accepted first, frozen before it starts: the queued worker does not start.
        resolve = swarm_module.resolve_target

        def resolve_then_freeze(*args: Any) -> Any:
            target = resolve(*args)
            freeze()
            return target

        monkeypatch.setattr(swarm_module, "resolve_target", resolve_then_freeze)
        start = await _start(client, swarm, "review-probe")
        [child] = (await _result(client, start["invocation_id"]))["swarm"]["children"]
        assert "frozen by the user until" in child["error"] and "session_id" not in child
        await _assert_all_released(client)


async def test_swarm_review_blocks_without_config_or_usable_slot(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    slots = root / "review-slots.json"
    async with Client(mcp) as client:
        slots.write_text(
            '{"version":1,"local":{"review-quick":{"provider":"claude","model":"opus"}}}'
        )
        start = await _start(client, swarm, "review-group review-quick", access="write")
        missing = await _result(client, start["invocation_id"])
        assert "not_configured" in missing["output"] and "provider" not in missing["output"]
        slots.write_text(
            json.dumps(
                {
                    "version": 1,
                    "local": {
                        "review-main": {"provider": "claude", "model": "opus"},
                        "review-verify": {"provider": "claude", "model": "blocked"},
                    },
                }
            )
        )
        provider_health.record(root, "claude", "auth", "blocked")
        start = await _start(client, swarm, "review-group review-verify", access="write")
        blocked = await _result(client, start["invocation_id"])
        assert "no fallback to review-main" in blocked["output"]
        assert "claude/blocked" in blocked["output"]


async def test_swarm_off_rejects_sub_boss_before_start(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    (root / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "off"}))
    async with Client(mcp) as client:
        task = _task(
            "lead-only", seat=None, provider="claude", provider_options={"model": "sonnet"}
        )
        res = await client.call_tool("start_agent", {"tasks": [task], "cwd": str(swarm)})
        assert res.is_error and "off" in str(res.content), res
        assert not (await _call(client, "list_invocations"))["invocations"]


async def test_review_slots_never_act_as_sub_boss(swarm: Path) -> None:
    async def refused(client: Client, **kwargs: Any) -> str:
        response = await client.call_tool(
            "start_agent", {"tasks": [_task("boss-x", **kwargs)], "cwd": str(swarm)}
        )
        assert response.is_error, response.structured_content
        return str(response.content)

    async with Client(mcp) as client:
        for seat in ("review-main", "review-verify", "security-reviewer"):
            assert "Review slots cannot act as sub_boss" in await refused(client, seat=seat)
        assert not (await _call(client, "list_invocations"))["invocations"]
        # The boss's own reviews still work, and their session does not turn into a group leader.
        review = await _start(
            client,
            swarm,
            "plain review",
            seat="review-main",
            swarm_role=None,
            enable_worker_channel=True,
        )
        result = await _result(client, review["invocation_id"])
        assert result["output"] == "ordinary" and "swarm" not in result
        assert "Review slots cannot act as sub_boss" in await refused(
            client, seat=None, session_id=result["session_id"]
        )


@pytest.mark.parametrize("status", ["failed", "blocked", "cancelled"])
async def test_sub_boss_retries_sessionless_start_in_place(swarm: Path, status: str) -> None:
    prompts = {"failed": "start-failed", "blocked": "lead-blocked", "cancelled": "lead-hold"}
    async with Client(mcp) as client:
        start = await _start(client, swarm, prompts[status], role="retry startup")
        assert "gather=false" in start["next"] and "wait(ids=" in start["next"]
        handle = start["invocation_id"]
        if status == "cancelled":
            await _until((swarm / "lead-ready").exists)
            await _call(client, "cancel", id=handle)
        ended = await _call(client, "wait", ids=[handle])
        if ended["updates"][0]["status"] == "running":
            assert ended["updates"][0]["reason"] == "execution_blocked"
            ended = await _call(client, "wait", ids=[handle])
        assert ended["updates"][0]["status"] == status
        assert not ended["updates"][0].get("session_id")
        thread = start["conversation_id"]
        retry = await _start(client, swarm, "boss-ok", conversation_id=thread)
        assert retry["conversation_id"] == thread and retry["invocation_id"] != handle
        result = await _result(client, retry["invocation_id"])
        assert result["session_id"] and result["swarm"]["children"][0]["status"] == "succeeded"
        history = await _call(client, "read_conversation", conversation_id=thread)
        assert history["tasks"][0]["status"] == status
        assert all(t.role == "retry startup" for t in _saved_turns(thread))
        assert history["tasks"][-1]["swarm_role"] == "sub_boss"


async def test_sub_boss_retry_rejects_other_threads_and_live_or_resumable_runs(swarm: Path) -> None:
    _limit(3)
    async with Client(mcp) as client:

        async def refused(
            thread: str, reason: str, manager: str = "test-chat", **kwargs: Any
        ) -> None:
            result = await client.call_tool(
                "start_agent",
                {
                    "tasks": [_task("lead-only", conversation_id=thread, **kwargs)],
                    "cwd": str(swarm),
                    "manager_session_id": manager,
                },
            )
            assert result.is_error and reason in str(result.content), result

        start = await _start(client, swarm, "lead-hold")
        await _until((swarm / "lead-ready").exists)
        thread = start["conversation_id"]
        await refused(thread, "running")
        (swarm / "lead-finish").touch()
        result = await _result(client, start["invocation_id"])
        assert result["session_id"]
        await refused(thread, "session_id")
        for role in ("worker", "sub_boss"):
            failed = await _start(client, swarm, "start-failed", swarm_role=role)
            waited = await _call(client, "wait", ids=[failed["invocation_id"]])
            assert waited["updates"][0]["status"] == "failed"
            thread = failed["conversation_id"]
            if role == "worker":
                await refused(thread, "previous sub_boss")
        await refused(thread, "this workspace", manager="another-chat")
        await refused(thread, "omit conversation_id", session_id=result["session_id"])
        await refused(thread, "ordinary task", bot="specialist")
        assert len((await _call(client, "list_invocations"))["invocations"]) == 3


async def test_concurrent_retries_start_only_one_lead(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.collab.service import CollabHub

    _limit(3)
    async with client_after_startup() as client, asyncio.timeout(25):
        failed = await _start(client, swarm, "start-failed")
        ended = await _call(client, "wait", ids=[failed["invocation_id"]])
        assert ended["updates"][0]["status"] == "failed"
        register = CollabHub.register_worker_channel
        both_checked = asyncio.Barrier(2)

        async def delayed(hub: CollabHub, **kwargs: Any) -> dict[str, str]:
            env = await register(hub, **kwargs)
            await both_checked.wait()
            return env

        monkeypatch.setattr(CollabHub, "register_worker_channel", delayed)
        args = {
            "tasks": [_task("lead-hold", conversation_id=failed["conversation_id"])],
            "cwd": str(swarm),
        }
        replies = await asyncio.gather(*(client.call_tool("start_agent", args) for _ in range(2)))
        (error,) = [r for r in replies if r.is_error]
        assert "busy" in str(error.content)
        (started,) = [r.structured_content for r in replies if not r.is_error]
        assert started and started["conversation_id"] == failed["conversation_id"]
        (swarm / "lead-finish").touch()
        await _result(client, str(started["invocation_id"]))
        await _assert_all_released(client)


async def test_sub_boss_retry_keeps_unsaved_record_locked_until_close(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save = Database.save
    attempts: list[int] = []

    def fail_once(
        db: Database, old: Conversation | None, new: Conversation, view: bytes | None
    ) -> int:
        if new.id == thread:
            attempts.append(len(new.tasks))
            if len(attempts) == 1:
                raise OSError("disk full")
        return save(db, old, new, view)

    async with Client(mcp) as client:
        failed = await _start(client, swarm, "start-failed")
        ended = await _call(client, "wait", ids=[failed["invocation_id"]])
        assert ended["updates"][0]["status"] == "failed"
        thread = failed["conversation_id"]
        monkeypatch.setattr(Database, "save", fail_once)
        result = await client.call_tool(
            "start_agent",
            {"tasks": [_task("lead-only", conversation_id=thread)], "cwd": str(swarm)},
        )
        assert result.is_error and "disk full" in str(result.content)
        listed = await _call(client, "list_invocations")
        assert not listed["restart_safe"] and len(listed["invocations"]) == 1
        assert attempts == [2]
    # Closing retries the rolled-back state with its original lock and snapshots.
    assert attempts == [2, 1]


async def test_swarm_receipt_children_omit_only_redundant_parent_lineage(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    main = {
        "provider": "claude",
        "model": "unavailable",
        "fallbacks": [{"provider": "claude", "model": "opus"}],
    }
    (root / "review-slots.json").write_text(
        json.dumps({"version": 1, "local": {"review-main": main}}), encoding="utf-8"
    )
    provider_health.record(root, "claude", "auth", "unavailable")
    async with Client(mcp) as client:
        start = await _start(client, swarm, "review-group review-quick", access="write")
        handle = start["invocation_id"]
        result = await _result(client, handle)
        [compact] = (await _call(client, "wait", ids=[handle]))["updates"]
        assert "swarm" not in compact and compact["output"] == result["output"]
        # Without this a resume would silently bring the leader back as an ordinary worker.
        assert compact["swarm_role"] == "sub_boss" and "bot" not in compact
        first, _resumed = result["swarm"]["children"]
        for removed in (
            "parent_invocation_id",
            "root_invocation_id",
            "dispatched_by",
            "dispatched_by_invocation_id",
        ):
            assert removed not in first
        assert first["invocation_id"]
        assert first["conversation_id"]
        assert first["session_id"]
        assert first["model"] == "opus"
        assert first["inherited_from"] == "review-main"
        assert first["seat_fallback"]["position"] == 1
        # Persisted lineage in read_conversation remains intact.
        history = await _call(client, "read_conversation", conversation_id=first["conversation_id"])
        task = history["tasks"][0]
        assert task["parent_invocation_id"] == handle == task["root_invocation_id"]
        assert task["dispatched_by_invocation_id"] == handle
        assert task["dispatched_by"]


@pytest.mark.parametrize("prefer", [True, False])
async def test_swarm_review_prefers_another_family_than_its_writers(
    swarm: Path, prefer: bool
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    if not prefer:
        (root / "review-settings.json").write_text(
            '{"version": 1, "prefer_different_family": false}'
        )
    (root / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "local": {
                    "review-main": {
                        "provider": "claude",
                        "model": "opus",
                        "fallbacks": [
                            {"provider": "claude", "model": "grok-5-fast"},
                            {"provider": "claude", "model": "gpt-6-mini"},
                        ],
                    }
                },
            }
        )
    )
    # The worker gets a worktree of its own beside the writing lead.
    for command in (
        ["init", "-q"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a"],
    ):
        subprocess.run(["git", *command], cwd=swarm, check=True, timeout=20)
    async with Client(mcp) as client:
        start = await _start(client, swarm, "family-lead", access="write")
        result = await _result(client, start["invocation_id"])
    assert len(result["swarm"]["children"]) == 2, result
    writer, reviewer = result["swarm"]["children"]
    assert writer["model"] == "sonnet" and "review_family" not in writer
    family = reviewer["review_family"]
    if not prefer:
        assert reviewer["model"] == "opus" and "seat_fallback" not in reviewer
        assert family["relation"] == "same" and "turned off" in family["note"]
        assert "no candidate" not in family["note"]
        return
    assert reviewer["model"] == "gpt-6-mini"
    assert family["relation"] == "different" and family["reviewer_family"] == "GPT"
    assert family["implementers"] == [
        {"model": "sonnet", "source": "task", "family": "Claude"},
        {"model": "grok-5", "source": "caller", "family": "Grok"},
    ]
    assert reviewer["seat_fallback"]["position"] == 2
    assert [item["model"] for item in reviewer["seat_fallback"]["skipped"]] == [
        "opus",
        "grok-5-fast",
    ]


async def test_swarm_judges_review_depth_without_dispatching(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = Path(os.environ["AGENTNAVE_DATA_DIR"]) / "seats.json"
    asked: list[DecisionRequest] = []

    class Decider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            asked.append(request)
            return {"depth": ChoiceAnswer("waived"), "waiver": ChoiceAnswer("comment")}

    monkeypatch.setattr(decision_engine, "client_for_config", Mock(return_value=Decider()))

    async def judge(client: Client, *args: str) -> dict[str, Any]:
        start = await _start(client, swarm, "depth " + json.dumps(["Fix a comment", *args]))
        result = await _result(client, start["invocation_id"])
        assert "children" not in result.get("swarm", {})
        return json.loads(result["output"])

    async with Client(mcp) as client:
        boss = await judge(client)
        assert boss["code"] == "not_enabled" and not asked
        file.write_text(json.dumps({**json.loads(file.read_text()), "picker": "decision"}))
        waived = await judge(client, "--description", "Only a comment")
        assert waived["review"]["depth"] == "waived" and "slots" not in waived["review"]
        assert "Dispatch no reviewer" in waived["next"]
        assert "no independent review" in waived["review"]["record"]
        [request] = asked
        assert "Fix a comment" in str(request.input) and "Only a comment" in str(request.input)
        assert "+3 -1 src/a.py" in str(request.input)
        raised = await judge(client, "--minimum", "deep")
        assert raised["review"]["slots"] == ["review-main", "review-verify"]
        assert raised["review"]["decided_by"] == "minimum"

        # Past the channel's 32 KiB the client cuts, says so, and nothing is waived.
        rows = "".join(f"1\t0\tdocs/说明-{index:04}.md\n" for index in range(3000))
        (swarm / "numstat").write_text(rows, encoding="utf-8")
        cut = await judge(client, "--description", "改" * 6000)
        assert cut["ok"] and cut["review"]["depth"] == "quick", cut
        assert "too long" in cut["review"]["reason"]
        assert "more files" in str(asked[-1].input) and "说明-0000" in str(asked[-1].input)
        deep = await judge(client, "--minimum", "deep")
        assert deep["review"]["depth"] == "deep"
        calls = len(asked)
        (swarm / "numstat").write_text(rows + "+secret = 1\n", encoding="utf-8")
        assert (await judge(client))["code"] == "invalid_argument"

        start = await _start(client, swarm, "misplaced x")
        refused = json.loads((await _result(client, start["invocation_id"]))["output"])
        assert not refused["ok"] and "review slot" in refused["error"]

        file.write_text("{")
        # A file that breaks while the lead runs is reported as broken, not as picker=boss.
        spec = SwarmSpec(
            1, "root", "group", "read", swarm, isolated=False, host=Host("codex", "env", "codex")
        )
        brief = {"prompt": "t", "access": "read"}
        for request in (
            review_depth(spec, SeatBrief.model_validate({**brief, "review": {"numstat": rows}})),
            choose(spec, SeatBrief.model_validate(brief)),
        ):
            with pytest.raises(RecommendationError) as broken:
                await request
            assert broken.value.code == "config_error"
            assert "picker=boss" not in broken.value.message
        assert len(asked) == calls


async def test_swarm_review_switches_are_read_on_every_request(
    swarm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    seats, settings = root / "seats.json", root / "review-settings.json"
    asked: list[DecisionRequest] = []

    class Decider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            asked.append(request)
            return {"depth": ChoiceAnswer("quick"), "waiver": ChoiceAnswer("none")}

    monkeypatch.setattr(decision_engine, "client_for_config", Mock(return_value=Decider()))
    spec = SwarmSpec(
        1, "root", "group", "read", swarm, isolated=False, host=Host("codex", "env", "codex")
    )
    ordinary = SeatBrief.model_validate({"prompt": "t", "access": "read"})
    depth = SeatBrief.model_validate(
        {"prompt": "t", "access": "read", "review": {"numstat": "1\t0\ta.py"}}
    )
    table = json.loads(seats.read_text())
    for picker in ("boss", "decision"):
        seats.write_text(json.dumps({**table, "picker": picker}))
        for on in (True, False):
            settings.write_text(json.dumps({"version": 1, "auto_depth": on}))
            listed = list_seats(spec)
            assert listed["picker"] == picker
            assert listed["review_settings"] == {
                "auto_depth": on,
                "prefer_different_family": True,
            }
            calls = len(asked)
            if on:
                found = await review_depth(spec, depth)
                assert cast(dict[str, Any], found["review"])["depth"] == "quick"
            else:
                with pytest.raises(RecommendationError) as off:
                    await review_depth(spec, depth)
                assert off.value.code == "not_enabled"
            assert len(asked) == calls + int(on)
            if picker == "boss":
                with pytest.raises(RecommendationError) as refused:
                    await choose(spec, ordinary)
                assert refused.value.code == "not_enabled"
    settings.write_text("{")
    listed = list_seats(spec)
    assert list(cast(dict[str, Any], listed["review_settings"])) == ["error"]
    assert listed["seats"] and listed["review_error"] is None
    with pytest.raises(RecommendationError) as broken:
        await review_depth(spec, depth)
    assert broken.value.code == "config_error"
    assert "review-settings.json" in broken.value.message
    assert len(asked) == 2


async def test_swarm_broken_review_settings_stop_the_reviewer_only(swarm: Path) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    (root / "review-settings.json").write_text("{")
    async with Client(mcp) as client:
        start = await _start(client, swarm, "review-one review-main", access="write")
        refused = json.loads((await _result(client, start["invocation_id"]))["output"])
        assert not refused["ok"] and "review-settings.json" in refused["error"]
        start = await _start(client, swarm, "boss-worker")
        result = await _result(client, start["invocation_id"])
        assert [child["seat"] for child in result["swarm"]["children"]] == ["worker-easy"]


async def test_swarm_isolated_review_pins_dispatch_head_warns_dirty_and_auto_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset[str]())
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    write_group_seats(
        root / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "enabled_roles": ["worker"],
            "worker": {"easy": {"provider": "claude", "model": "claude-sonnet-4-6"}},
        },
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
    _limit(1)

    fake_script = (
        "import html, json, os, pathlib, subprocess, sys\n"
        "prompt = sys.stdin.read()\n"
        "cwd = pathlib.Path.cwd()\n"
        "git = ['git', '-c', 'commit.gpgsign=false', '-c', 'user.name=T', '-c', 'user.email=t@t']\n"
        "py = os.environ.get('AGENTNAVE_WORKER_PYTHON', sys.executable)\n"
        "if '<swarm_updates>' in prompt:\n"
        "    body = html.unescape(prompt.split('<swarm_updates>', 1)[1].split('</swarm_updates>', 1)[0])\n"
        "    print(json.dumps({'type': 'result', 'result': body, 'session_id': 'sess-lead', 'num_turns': 1, 'is_error': False}))\n"
        "elif 'UNBORN_ISO' in prompt:\n"
        "    proc = subprocess.run([py, '-m', 'agentnave.collab.worker_cli', 'dispatch', 'REV', '--seat', 'review-main', '--role', 'review', '--access', 'read', '--isolation'], capture_output=True, text=True)\n"
        "    print(json.dumps({'type': 'result', 'result': proc.stdout, 'session_id': 'sess-unborn', 'num_turns': 1, 'is_error': False}))\n"
        "elif 'LEAD_PIN_REVIEW' in prompt:\n"
        "    (cwd / 'app.py').write_text('v = 1\\n', encoding='utf-8')\n"
        "    subprocess.run([*git, 'add', 'app.py'], check=True)\n"
        "    subprocess.run([*git, 'commit', '-q', '-m', 'v1'], check=True)\n"
        "    v1 = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
        "    (cwd / 'dirty.txt').write_text('wip\\n', encoding='utf-8')\n"
        "    disp_raw = subprocess.check_output([py, '-m', 'agentnave.collab.worker_cli', 'dispatch', 'REV_BODY', '--seat', 'review-main', '--role', 'review', '--access', 'read', '--isolation'], text=True)\n"
        "    disp = json.loads(disp_raw)\n"
        "    assert disp['ok'] is True and disp['isolation_base_oid'] == v1, disp\n"
        "    assert any('dirty.txt' in w for w in disp.get('warnings', [])), disp\n"
        "    (cwd / 'dirty.txt').unlink()\n"
        "    (cwd / 'app.py').write_text('v = 2\\n', encoding='utf-8')\n"
        "    subprocess.run([*git, 'add', 'app.py'], check=True)\n"
        "    subprocess.run([*git, 'commit', '-q', '-m', 'v2'], check=True)\n"
        "    v2 = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
        "    (cwd / 'meta.ignored').write_text(json.dumps({'v1': v1, 'v2': v2, 'disp': disp}), encoding='utf-8')\n"
        "    print(json.dumps({'type': 'result', 'result': 'dispatched', 'session_id': 'sess-lead', 'num_turns': 1, 'is_error': False}))\n"
        "elif 'REV_BODY' in prompt:\n"
        "    (cwd / 'cache.ignored').write_text('tmp', encoding='utf-8')\n"
        "    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
        "    content = (cwd / 'app.py').read_text(encoding='utf-8').strip()\n"
        "    has_dirty = (cwd / 'dirty.txt').exists()\n"
        "    out = json.dumps({'head': head, 'content': content, 'has_dirty': has_dirty, 'cwd': str(cwd)})\n"
        "    print(json.dumps({'type': 'result', 'result': out, 'session_id': 'sess-rev', 'num_turns': 1, 'is_error': False}))\n"
    )
    write_fake_cli(bin_dir, "claude", fake_script)

    unborn = tmp_path / "unborn"
    unborn.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=unborn, check=True, timeout=20)

    repo = tmp_path / "repo"
    repo.mkdir()
    git = [
        "git",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
    ]
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True, timeout=20)
    (repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    (repo / "app.py").write_text("v = 0\n", encoding="utf-8")
    subprocess.run([*git, "add", ".gitignore", "app.py"], cwd=repo, check=True, timeout=20)
    subprocess.run([*git, "commit", "-q", "-m", "base"], cwd=repo, check=True, timeout=20)

    async with client_after_startup() as client:
        # 1. Unborn repo: dispatch --isolation refuses at enqueue time instead of falling back.
        unborn_start = await _start(client, unborn, "UNBORN_ISO", access="write")
        unborn_res = await _result(client, unborn_start["invocation_id"])
        unborn_disp = json.loads(unborn_res["output"])
        assert unborn_disp["ok"] is False
        assert not unborn_res["swarm"].get("children")

        # 2. Isolated lead pins HEAD v1 on dispatch, warns on dirty.txt, commits v2 before turn end;
        #    reviewer launches at v1, sees v1 (not v2 or dirty.txt), preserves cross-family, and auto-releases.
        start = await _call(
            client,
            "start_agent",
            cwd=str(repo),
            manager_session_id="boss-swarm-pin",
            tasks=[
                {
                    "role": "check",
                    "prompt": "LEAD_PIN_REVIEW",
                    "seat": "worker-easy",
                    "access": "write",
                    "isolation": {},
                    "swarm_role": "sub_boss",
                }
            ],
        )
        wt_lead = Path(start["isolation"]["path"])
        waited = await _call(
            client,
            "wait",
            ids=[start["invocation_id"]],
            detail="full",
            manager_session_id="boss-swarm-pin",
        )
        assert waited["all_finished"], waited
        result = cast(dict[str, Any], waited["updates"][0])
        assert result["status"] == "succeeded", json.dumps(result, ensure_ascii=False)
        meta = json.loads((wt_lead / "meta.ignored").read_text(encoding="utf-8"))
        [child] = result["swarm"]["children"]
        assert child["seat"] == "review-main"
        assert child["model"] == "gemini-2.5-pro"
        assert child["isolation_base_oid"] == meta["v1"]
        assert child["review_family"]["relation"] == "different"
        assert child["review_family"]["implementers"] == [
            {"model": "claude-sonnet-4-6", "source": "task", "family": "Claude"}
        ]
        [event] = json.loads(result["output"])["events"]
        rev_out = json.loads(event["output"])
        wt_rev = Path(event["isolation_path"])
        assert wt_rev != wt_lead
        assert rev_out["head"] == meta["v1"]
        assert rev_out["content"] == "v = 1"
        assert rev_out["has_dirty"] is False
        assert not wt_rev.exists()
        lead_head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=wt_lead, check=True, capture_output=True, text=True
        ).stdout.strip()
        assert lead_head == meta["v2"]
        assert lead_head != meta["v1"]
        await _assert_all_released(client)


@pytest.mark.parametrize("trigger", ["cancel", "revoked", "sleeping"])
async def test_swarm_dispatch_isolation_refuses_if_parent_stops_during_head_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trigger: str
) -> None:
    from agentnave import swarm as swarm_module
    from agentnave.collab.sidecar import SidecarError, WorkerBinding
    from agentnave.swarm_seats import Target

    cancel = asyncio.Event()
    fake_manager = Mock()
    fake_manager.cancel_event_of.return_value = cancel
    fake_conversations = Mock()
    fake_conversations.root = tmp_path
    fake_conversations.manager = fake_manager

    coordinator = SwarmCoordinator(fake_conversations)
    spec = SwarmSpec(
        1, "lead-1", "group-1", "write", tmp_path, isolated=True, host=Host("codex", "env")
    )
    coordinator.track(spec, tmp_path, {})
    group = coordinator.groups["lead-1"]
    binding = WorkerBinding(
        invocation_id="lead-1",
        workspace_id="ws-1",
        conversation_id="group-1",
        token="tok",
        allowed_refs={},
        dropbox_dir=tmp_path,
        managed_parent=tmp_path,
        swarm=spec,
    )

    def fake_resolve(*_args: object, **_kwargs: object) -> Target:
        return Target(
            provider="claude",
            account=None,
            options={"model": "gemini-2.5-pro"},
            seat="review-main",
            cwd=tmp_path,
            resumed=None,
            fallback=None,
        )

    monkeypatch.setattr(swarm_module, "resolve_target", fake_resolve)

    def snapshot_while_stopping(_cwd: Path) -> tuple[str, tuple[str, ...]]:
        if trigger == "cancel":
            cancel.set()
        elif trigger == "revoked":
            binding.revoked.set()
        else:
            group.sleeping = True
        return "a" * 40, ()

    monkeypatch.setattr(swarm_module, "_snapshot_isolation_head", snapshot_while_stopping)

    with pytest.raises(SidecarError) as exc:
        await coordinator.handle_action(
            binding,
            "dispatch",
            {
                "action": "dispatch",
                "role": "review",
                "prompt": "review",
                "access": "read",
                "seat": "review-main",
                "isolation": True,
            },
        )
    assert exc.value.status == 409 and exc.value.code == "parent_stopping"
    assert not group.children and not coordinator.parents and coordinator.in_flight == 0
