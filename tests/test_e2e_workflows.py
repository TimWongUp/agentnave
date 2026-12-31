"""Real stdio workflows. Set E2E_SAMPLES=5 and run pytest -s for local timings."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from time import perf_counter
from typing import Any

import pytest
from fake_cli import CLAUDE_OVER_PRINT, fake_cli_launcher, write_fake_cli
from jsonschema import Draft202012Validator
from mcp import Client, StdioServerParameters

from agentnave.core import TASK_SEPARATOR

pytestmark = pytest.mark.asyncio
SAMPLES = int(os.environ.get("E2E_SAMPLES", "0"))

_WORKER = r"""
import json, subprocess, sys, time, uuid
from pathlib import Path

def emit(**event):
    print(json.dumps(event), flush=True)

raw = sys.stdin.read()
prompt = raw.split(SEPARATOR, 1)[0].strip()
sid = 'native-hold' if prompt == 'hold' else str(uuid.uuid4())
emit(type='system', subtype='init', session_id=sid)
if prompt == 'hold':
    time.sleep(30)
if prompt.startswith('gate-'):
    for text in ['old', 'checking   files', 'commit\n  ready']:
        emit(type='assistant', message={'content':[{'type':'text','text':text}]})
    emit(type='assistant', message={'content':[{'type':'tool_use','id':'t1','name':'Bash'}]})
    for _ in range(1500):
        if GATE.exists():
            break
        time.sleep(.01)
    else:
        raise TimeoutError('no gate')
reply = 'meeting-answer-' + sid
if prompt.startswith(('gate-', 'bench-')):
    name = prompt + '.txt'
    Path(name).write_text('one\n')
    subprocess.run(['git','add',name], check=True)
    subprocess.run(['git','commit','-qm',name], check=True)
    if prompt == 'gate-b':
        Path(name).write_text('one\ntwo\n')
    reply = f'## 交付头\n- **结论**：committed {name}\n- **产物**：`{name}`\n'
elif prompt == 'dirty':
    Path('tracked').write_text('changed')
elif 'forward-check' in prompt:
    reply = raw
emit(type='result', subtype='success', result=reply, session_id=sid,
     usage={'input_tokens':32,'output_tokens':8}, num_turns=1, is_error=False)
"""


@pytest.fixture
def server(tmp_path: Path) -> StdioServerParameters:
    root = tmp_path / "data"
    root.mkdir()
    script = write_fake_cli(
        tmp_path,
        "claude",
        f"SEPARATOR={TASK_SEPARATOR!r}\nfrom pathlib import Path\nGATE=Path({str(tmp_path / 'go')!r})\n"
        + _WORKER,
    )
    # Pin the executable even if a developer has a real CLI installed.
    code = (
        """\
# Match conftest before schemas bind the detected host. Explicit AGENTNAVE_HOST still wins.
from agentnave import host
def no_process(pid):
    raise OSError("ignore parent host")
host.read_process_parent = host.read_process_argv = no_process
"""
        + CLAUDE_OVER_PRINT
        + f"""\
ClaudeAdapter.executable_path = lambda self: {str(fake_cli_launcher(script))!r}
from agentnave.core import InvocationManager
InvocationManager.spawn_interval = (0.0, 0.0)
from agentnave import mcp_server
mcp_server.main()
"""
    )
    return StdioServerParameters(
        command=sys.executable,
        args=["-c", code],
        env={
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "AGENTNAVE_DATA_DIR": str(root),
            "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
            "PYTHONUTF8": "1",
            "GIT_CONFIG_GLOBAL": os.environ["GIT_CONFIG_GLOBAL"],
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    (path / "tracked").write_text("original")
    for args in (
        ["init", "-b", "main"],
        ["config", "user.name", "Test"],
        ["config", "user.email", "t@example.com"],
        ["add", "."],
        ["commit", "-m", "base"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    return path


async def call(client: Client, tool: str, manager: str = "chat-a", **kwargs: Any) -> dict[str, Any]:
    async with asyncio.timeout(25):
        if tool != "decide_answers":
            kwargs["manager_session_id"] = manager
        result = await client.call_tool(tool, kwargs)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


def task(prompt: str, **options: Any) -> dict[str, Any]:
    return dict(role=prompt, provider="claude", prompt=prompt, **options)


def elapsed(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


async def test_tools(server: StdioServerParameters, tmp_path: Path) -> None:
    core = {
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
    }
    for enabled in (False, True):
        if enabled:
            bot = dict(id="alpha", description="test", provider="claude", account="a", model="m")
            (tmp_path / "data/bots.json").write_text(json.dumps({"version": 1, "bots": [bot]}))
            (tmp_path / "data/settings.json").write_text(
                '{"version":1,"extensions":{"score":true,"specialists":true,"voice":true,"memory_dream":true}}'
            )
        async with Client(server) as client:
            tools = (await client.list_tools(cache_mode="refresh")).tools
            times: list[float] = []
            for _ in range(SAMPLES):
                start = perf_counter()
                await client.list_tools(cache_mode="refresh")
                times.append(elapsed(start))
            sizes: dict[str, int] = {}
            for tool in tools:
                Draft202012Validator.check_schema(tool.input_schema)
                sizes[tool.name] = len(
                    json.dumps(
                        {"description": tool.description, "inputSchema": tool.input_schema},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).encode()
                )
            print(
                "tools",
                enabled,
                sum(sizes.values()),
                sizes["run_round"],
                sizes["start_agent"],
                times,
            )
            assert sizes.keys() == core | (
                {"score", "start_bot", "specialist_library"} if enabled else set()
            )
            assert sizes["run_round"] <= 3200
            if not enabled:
                assert sum(sizes.values()) <= 23000


async def release(client: Client, iso: dict[str, Any]) -> None:
    request = dict(action="release", id=iso["id"])
    check = await call(client, "isolated_dirs", **request)
    assert check["status"] == "confirmation_required"
    done = await call(client, "isolated_dirs", confirmation=check["confirmation"], **request)
    assert done["status"] == "deleted" and not Path(iso["path"]).exists()


async def writes(client: Client, repo: Path, names: list[str], gate: Path | None = None) -> float:
    tasks = [task(name, access="write", isolation={}) for name in names]
    start = perf_counter()
    batch = await call(client, "start_agent", tasks=tasks, cwd=str(repo))
    rows = batch.get("results", [batch])
    ids = [row["invocation_id"] for row in rows]
    assert len(set(ids)) == len(names)
    assert len({row["isolation"]["path"] for row in rows}) == len(names)
    if gate:
        async with asyncio.timeout(12):
            while True:
                live = (await call(client, "wait", ids=ids, wait_seconds=0))["updates"]
                if len(live) == 2 and all(
                    row.get("activity", {}).get("tool_name") == "Bash" for row in live
                ):
                    break
                await asyncio.sleep(0.03)
        for row in live:
            assert row["progress_heads"] == ["checking files", "commit ready"]
            assert row["activity"]["kind"] == "tool"
        gate.touch()
    done = await call(client, "wait", ids=ids, gather=True, detail="card")
    ms = elapsed(start)
    assert done["all_finished"] and len(done["updates"]) == len(names)
    by_id = {row["invocation_id"]: row for row in done["updates"]}
    for name, row in zip(names, rows, strict=True):
        update = by_id[row["invocation_id"]]
        facts = update["facts"]
        assert facts["status"] == "succeeded" and facts["changed_file_count"] == 1
        assert facts.get("uncommitted_changes", False) is (name == "gate-b")
        assert "1 file changed" in facts["diff_shortstat"]
        assert facts["usage"] == {"input_tokens": 32, "output_tokens": 8}
        filename = name + ".txt"
        assert "committed " + filename in update["conclusion"]
        iso = row["isolation"]
        assert (Path(iso["path"]) / filename).exists() and not (repo / filename).exists()
        if gate:
            ledger = await call(
                client,
                "read_conversation",
                conversation_id=row["conversation_id"],
                mode="artifacts",
            )
            (item,) = ledger["items"]
            assert filename in item["declared"] and item["usage"] == facts["usage"]
            assert item["isolation"]["diff_shortstat"] == facts["diff_shortstat"]
        await release(client, iso)
    assert not (await call(client, "isolated_dirs", action="list"))["items"]
    return ms


async def test_parallel_delivery(server: StdioServerParameters, repo: Path, tmp_path: Path) -> None:
    async with Client(server) as client:
        await writes(client, repo, ["gate-a", "gate-b"], tmp_path / "go")
        for _ in range(SAMPLES):
            for count in (1, 2):
                print("writes", count, await writes(client, repo, ["bench-a", "bench-b"][:count]))


async def test_read_only(server: StdioServerParameters, repo: Path) -> None:
    async with Client(server) as client:
        for prompt in ("dirty", "clean"):
            started = await call(
                client,
                "start_agent",
                tasks=[task(prompt, access="read", isolation={})],
                cwd=str(repo),
            )
            done = await call(client, "wait", ids=[started["invocation_id"]], detail="full")
            (row,) = done["updates"]
            assert row["status"] == "succeeded"
            if prompt == "dirty":
                assert "access=read" in str(row["warnings"]) and "tracked" in str(row["warnings"])
                await release(client, started["isolation"])
            else:
                assert not row.get("warnings") and row["isolation"]["auto_released"]
                assert not Path(started["isolation"]["path"]).exists()


async def test_review_handoff(server: StdioServerParameters, tmp_path: Path) -> None:
    async with Client(server) as client:
        show = await call(
            client,
            "run_round",
            cwd=str(tmp_path),
            title="Discussion",
            members=[dict(id=s, provider="claude") for s in "ab"],
            seats=["a", "b"],
            order="parallel",
            review=True,
            prompt="discuss",
        )
        rid = show["round"]["round_id"]
        (review,) = (await call(client, "wait", ids=[rid]))["rounds"]
        assert review["reason"] == "review_needed"
        decided = await call(
            client, "decide_answers", round_id=rid, decisions={"a": "publish", "b": "publish"}
        )
        assert len(decided["committed"]) == 2
        released = await call(
            client, "handoff", release=True, title="Next", note="continue", cwd=str(tmp_path)
        )
    assert server.env is not None
    server.env["AGENTNAVE_HOST"] = "codex"
    async with Client(server) as client:
        claimed = await call(client, "handoff", "chat-b", workspace_id=released["workspace_id"])
        assert claimed["status"] == "claimed"
        view = await call(client, "read_conversation", "chat-b", conversation_id=show["group_id"])
        answers = [e for e in view["messages"] if e["kind"] == "answer"]
        assert len(answers) == 2 and all(e["text"].startswith("meeting-answer-") for e in answers)
        forwarded = await call(
            client,
            "start_agent",
            "chat-b",
            cwd=str(tmp_path),
            tasks=[task("forward-check", forward=[answers[0]["message_id"]])],
        )
        (row,) = (await call(client, "wait", "chat-b", ids=[forwarded["invocation_id"]]))["updates"]
        assert answers[0]["text"] in row["output"] and answers[1]["text"] not in row["output"]


_ACP = r"""
import json, sys

def send(**data):
    print(json.dumps({'jsonrpc':'2.0',**data}),flush=True)

initialized=False
for line in sys.stdin:
    msg=json.loads(line)
    method=msg['method']
    params=msg.get('params',{})
    if method=='initialize':
        initialized=True
        send(id=msg['id'],result={'protocolVersion':1})
    elif method=='session/new':
        sid='local-session'
        opened=method
        send(id=msg['id'],result={'sessionId':sid})
    elif method=='session/load':
        sid=params['sessionId']
        opened=method
        send(id=msg['id'],result=None)
    elif method=='session/prompt':
        assert initialized and params['sessionId']==sid
        send(id=900,method='session/request_permission',params={
            'sessionId':sid,'toolCall':{'toolCallId':'read'},
            'options':[{'optionId':'yes','kind':'allow_once','name':'Allow'}]})
        decision=json.loads(sys.stdin.readline())
        assert decision['id']==900 and decision['result']['outcome']['optionId']=='yes'
        send(method='session/update',params={'sessionId':sid,'update':{
            'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':opened}}})
        send(id=msg['id'],result={'stopReason':'end_turn','usage':{'inputTokens':20,'outputTokens':4}})
"""


async def test_acp(tmp_path: Path) -> None:
    script = tmp_path / "acp.py"
    script.write_text(_ACP)
    for _ in range(max(1, SAMPLES)):
        payload: dict[str, str] = {"prompt": "check", "cwd": str(tmp_path)}
        for method in ("session/new", "session/load"):
            start = perf_counter()
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "agentnave.acp_core",
                    "--permission-mode",
                    "allow_all",
                    "--",
                    sys.executable,
                    str(script),
                ],
                input=json.dumps(payload) + "\n",
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )
            ms = elapsed(start)
            assert proc.returncode == 0, (proc.stdout, proc.stderr)
            events = [json.loads(line) for line in proc.stdout.splitlines()]
            (result,) = [e["result"] for e in events if e["event"] == "result"]
            assert result["status"] == "SUCCESS" and result["response"] == method
            assert result["usage"] == {"input_tokens": 20, "output_tokens": 4}
            assert result["conversation_id"] == "local-session"
            payload["session_id"] = result["conversation_id"]
            if method == "session/new":
                print("acp", ms)


async def test_host_closed(server: StdioServerParameters, tmp_path: Path) -> None:
    async with Client(server) as client:
        started = await call(client, "start_agent", cwd=str(tmp_path), tasks=[task("hold")])
        db = tmp_path / "data/agentnave.db"
        with closing(sqlite3.connect(db)) as conn:
            async with asyncio.timeout(10):
                while conn.execute("SELECT session_id FROM tasks").fetchone() != ("native-hold",):
                    await asyncio.sleep(0.03)
    # MCP stdio transport closes stdin and waits for the child on context exit.
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT status,session_id FROM tasks").fetchone() == (
            "cancelled",
            "native-hold",
        )
    async with Client(server) as client:
        (item,) = (await call(client, "list"))["conversations"]
        view = await call(client, "read_conversation", conversation_id=started["conversation_id"])
        for entry in (item, view["tasks"][-1]):
            assert (
                entry["interrupted_reason"] == "host_closed"
                and entry["session_id"] == "native-hold"
            )
