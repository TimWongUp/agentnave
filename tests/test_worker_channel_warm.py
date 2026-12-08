# pyright: reportPrivateUsage=false
"""Worker channel slots that follow a kept process across turns (ADR-0146).

End-to-end cases run bots on the fake agy ACP process, whose `worker` case calls worker_cli."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from mcp.client import Client

from agentnave import mcp_runtime, native_prompts
from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.adapters.base import AdapterHooks
from agentnave.collab.mail_db import MailDB
from agentnave.collab.sidecar import (
    ENV_AUTH,
    ENV_DROPBOX,
    ENV_ENDPOINT,
    ENV_PYTHON,
    BotMemoryDirs,
    SidecarError,
    WorkerSidecar,
)
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.models import InvocationResult, InvocationStatus
from agentnave.t3 import reset_t3_mode_cache

BOSS = "boss-warm"
ENV_NAMES = sorted([ENV_ENDPOINT, ENV_AUTH, ENV_DROPBOX, ENV_PYTHON])
_POSIX_AGY_CLEAN = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Antigravity clean accounts are unsupported on Windows (ADR-0144)",
)


def _meetings_mode(_host: Host) -> Literal["meetings"]:
    return "meetings"


def _payload(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value)


def _plan(plan: dict[str, Any]) -> str:
    return "PLAN=" + json.dumps(plan)


_ACTIONS = [
    ["note", "warm note"],
    ["milestone", "--phase", "p", "--summary", "s"],
    ["recall-memory", "--query", "anything"],
]


def _setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    teams: dict[str, list[dict[str, str]]],
) -> tuple[Path, Path]:
    program = tmp_path / ("agy.py" if os.name == "nt" else "agy")
    program.write_text(f"#!{sys.executable}\n" + fake_agy, encoding="utf-8")
    program.chmod(0o755)
    executable = program
    if os.name == "nt":
        executable = tmp_path / "agy.cmd"
        executable.write_text(f'@"{sys.executable}" "{program}" %*\r\n', encoding="utf-8")

    def resolve(_adapter: AntigravityAdapter) -> str:
        return str(executable)

    def installed(_self: object) -> bool:
        return True

    monkeypatch.setattr(AntigravityAdapter, "executable_path", resolve)
    monkeypatch.setattr(AdapterHooks, "is_installed", installed)
    monkeypatch.setenv("FAKE_AGY_CASE", "worker")
    monkeypatch.setenv("FAKE_AGY_SID", "pid")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("GEMINI_HOME", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    reset_t3_mode_cache()
    clean_dir = tmp_path / "clean-agy"
    clean_dir.mkdir()
    account = {
        "id": "agy-clean",
        "provider": "antigravity",
        "label": "干净",
        "dir": str(clean_dir),
        "managed": True,
        "kind": "clean",
    }
    (data_dir / "accounts.json").write_text(
        json.dumps({"version": 1, "accounts": [account]}), encoding="utf-8"
    )
    bots: list[dict[str, Any]] = []
    for bot_id, team in teams.items():
        bot_dir = tmp_path / ".agentnave-bots" / bot_id
        bot_dir.mkdir(parents=True)
        bots.append(
            {
                "id": bot_id,
                "description": f"{bot_id} bot",
                "provider": "antigravity",
                "account": "agy-clean",
                "model": "gemini-example-low",
                "dir": str(bot_dir),
                "team": team,
            }
        )
    (data_dir / "bots.json").write_text(json.dumps({"version": 1, "bots": bots}), encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    rooms = {
        "version": 1,
        "rooms": [
            {
                "id": "dm-solo",
                "kind": "direct",
                "title": "单聊",
                "bots": [next(iter(teams))],
                "cwd": str(work),
                "access": "read",
            }
        ],
    }
    (data_dir / "bot-rooms.json").write_text(json.dumps(rooms), encoding="utf-8")
    return data_dir, work


@pytest.fixture
def runtimes(monkeypatch: pytest.MonkeyPatch) -> list[mcp_runtime.Runtime]:
    created: list[mcp_runtime.Runtime] = []
    original = mcp_runtime.Runtime.__init__

    def init(self: mcp_runtime.Runtime) -> None:
        original(self)
        created.append(self)

    monkeypatch.setattr(mcp_runtime.Runtime, "__init__", init)
    return created


async def _start(client: Client, bot: str, plan: dict[str, Any], cwd: Path, **extra: Any) -> str:
    result = await client.call_tool(
        "start_bot",
        {
            "bot": bot,
            "prompt": f"warm task\n{_plan(plan)}",
            "cwd": str(cwd),
            "manager_session_id": BOSS,
            **extra,
        },
    )
    assert not result.is_error, result.content
    return str(_payload(result.structured_content)["invocation_id"])


async def _finished(rt: mcp_runtime.Runtime, invocation_id: str) -> InvocationResult:
    result = await rt.conversations.manager.wait(invocation_id, 30)
    assert result is not None
    await rt.conversations.wait_settled(invocation_id)
    return result


def _turn(result: InvocationResult) -> dict[str, Any]:
    assert result.status is InvocationStatus.SUCCEEDED, result
    return json.loads(result.output)


def _assert_channel_ok(turn: dict[str, Any]) -> None:
    assert turn["env"] == ENV_NAMES
    assert turn["calls"] and all(call.get("ok") is True for call in turn["calls"]), turn["calls"]


def _child(rt: mcp_runtime.Runtime, bot: str) -> str:
    conversations = rt.conversations
    for invocation_id in conversations.collab.delegation.delegated_invocations:
        conversation_id, task_id = conversations.task_invocations[invocation_id]
        record = conversations.records[conversation_id]
        if any(task.id == task_id and task.bot == bot for task in record.state.tasks):
            return invocation_id
    raise AssertionError(f"no delegated {bot}")


async def _until(predicate: Any, timeout: float = 30.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.05)


def _post(endpoint: str, token: str) -> int:
    request = urllib.request.Request(
        endpoint,
        data=json.dumps({"action": "note", "body": "idle"}).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return exc.code


async def _assert_idle(sidecar: WorkerSidecar, token: str) -> None:
    assert sidecar.endpoint is not None
    assert await asyncio.to_thread(_post, sidecar.endpoint, token) == 401
    with pytest.raises(SidecarError) as refused:
        await sidecar.dispatch_action(None, token, {"action": "note", "body": "idle"})
    assert refused.value.status == 401


@_POSIX_AGY_CLEAN
@pytest.mark.asyncio
async def test_bot_resume_reuses_kept_process_and_its_idle_channel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    data_dir, work = _setup(tmp_path, monkeypatch, fake_agy, {"solo": []})
    async with Client(mcp) as client:
        rt = runtimes[-1]
        manager = rt.conversations.manager
        sidecar = rt.conversations.collab.sidecar
        first_id = await _start(client, "solo", {"actions": _ACTIONS}, work)
        first_result = await _finished(rt, first_id)
        first = _turn(first_result)
        _assert_channel_ok(first)
        assert first["dropbox"] == first_id
        token = manager.warm_channel_auth("antigravity", first["sid"])
        assert token is not None and token in native_prompts._EPHEMERAL_SECRETS
        assert token not in first_result.output and first["auth"] != token
        # Idle between turns: the kept process holds the slot, but nothing is served.
        await _assert_idle(sidecar, token)
        dropbox = data_dir / "mail-drop" / first["dropbox"]
        (dropbox / "inbox" / "stale.json").write_text(
            json.dumps({"token": token, "payload": {"action": "note", "body": "stale"}}),
            encoding="utf-8",
        )
        await asyncio.sleep(0.5)
        assert (dropbox / "inbox" / "stale.json").exists()
        assert not (dropbox / "outbox" / "stale.json").exists()
        assert sidecar.restart_safe()

        second_id = await _start(
            client, "solo", {"actions": _ACTIONS}, work, session_id=first["sid"]
        )
        second = _turn(await _finished(rt, second_id))
        _assert_channel_ok(second)
        # The same process served the resume, through the same channel slot with fresh quotas.
        assert (second["pid"], second["turn"]) == (first["pid"], 2)
        assert second["dropbox"] == first["dropbox"] and second["sid"] == first["sid"]
        assert second["calls"][0]["remaining"] == first["calls"][0]["remaining"]
        assert not (dropbox / "outbox" / "stale.json").exists()
        assert manager.warm_channel_auth("antigravity", first["sid"]) == token
        await _assert_idle(sidecar, token)

        # Once the kept process is gone, so is its slot: secret, directory and token.
        await manager.evict_warm_session(second_id)
        assert token not in native_prompts._EPHEMERAL_SECRETS
        assert not dropbox.exists()
        with pytest.raises(SidecarError):
            await sidecar.dispatch_action(None, token, {"action": "note", "body": "x"})


@_POSIX_AGY_CLEAN
@pytest.mark.asyncio
async def test_queued_turn_and_room_resume_reuse_the_kept_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    _data, work = _setup(tmp_path, monkeypatch, fake_agy, {"solo": []})
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    monkeypatch.setattr(mcp_runtime, "orchestration_mode", _meetings_mode)
    async with Client(mcp) as client:
        rt = runtimes[-1]
        first_id = await _start(client, "solo", {"actions": _ACTIONS, "sleep": 1.0}, work)
        queued = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": first_id,
                "mode": "queue",
                "message": "follow up\n" + _plan({"actions": _ACTIONS}),
                "manager_session_id": BOSS,
            },
        )
        assert not queued.is_error, queued.content
        first = _turn(await _finished(rt, first_id))
        _assert_channel_ok(first)
        follow_id = str(rt.conversations.collab.continuations[first_id]["next_invocation_id"])
        follow = _turn(await _finished(rt, follow_id))
        _assert_channel_ok(follow)
        assert (follow["pid"], follow["turn"], follow["dropbox"]) == (
            first["pid"],
            2,
            first["dropbox"],
        )

        room = {"room_id": "dm-solo", "wait": True, "manager_session_id": "tray-dm"}
        opened = await client.call_tool(
            "run_bot_room", {**room, "prompt": "hi\n" + _plan({"actions": _ACTIONS})}
        )
        assert not opened.is_error, opened.content
        room_invocation = _payload(opened.structured_content)["round"]["seats"][0]["invocation_id"]
        refused = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": room_invocation,
                "mode": "cancel_queue",
                "manager_session_id": "tray-dm",
            },
        )
        assert refused.is_error and "non-task invocation" in str(refused.content)
        group_id = str(_payload(opened.structured_content)["group_id"])
        again = await client.call_tool(
            "run_bot_room",
            {
                **room,
                "conversation_id": group_id,
                "prompt": "more\n" + _plan({"actions": _ACTIONS}),
            },
        )
        assert not again.is_error, again.content
        outputs = [
            json.loads(seat.output)
            for round_ in rt.conversations.records[group_id].state.rounds
            for seat in round_.seats
            if seat.output
        ]
        assert len(outputs) == 2
        for turn in outputs:
            _assert_channel_ok(turn)
        assert outputs[1]["pid"] == outputs[0]["pid"] and outputs[1]["turn"] == 2
        assert outputs[1]["dropbox"] == outputs[0]["dropbox"]


_TREE = {
    "lead": [{"kind": "bot", "id": "mid"}, {"kind": "bot", "id": "leaf"}],
    "mid": [{"kind": "bot", "id": "leaf"}],
    "leaf": [],
}


@_POSIX_AGY_CLEAN
@pytest.mark.asyncio
async def test_sleeping_parent_stays_warm_and_wakes_on_its_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    _data, work = _setup(tmp_path, monkeypatch, fake_agy, _TREE)
    monkeypatch.setattr(mcp_runtime, "orchestration_mode", _meetings_mode)
    async with Client(mcp) as client:
        rt = runtimes[-1]
        manager = rt.conversations.manager
        sidecar = rt.conversations.collab.sidecar
        plan = {
            "dispatch": [{"target": "leaf", "plan": {"actions": [["note", "leaf"]], "sleep": 1.5}}],
            "woken": [
                ["note", "woken"],
                ["dispatch", "--target", "leaf", "--prompt", "missing source"],
            ],
        }
        lead = await _start(client, "lead", plan, work)
        await _until(lambda: manager._records[lead].awaiting_delegates)
        leaf = _child(rt, "leaf")
        send_args = {"mode": "steer", "message": "follow-up", "manager_session_id": BOSS}
        parked = await client.call_tool("send_to_agent", {**send_args, "invocation_id": lead})
        assert parked.is_error and "awaiting delegated children" in str(parked.content)
        queued = await client.call_tool(
            "send_to_agent", {**send_args, "invocation_id": lead, "fallback": "queue"}
        )
        assert not queued.is_error
        assert _payload(queued.structured_content)["takes_effect"] == "next_turn"
        child = await client.call_tool(
            "send_to_agent", {**send_args, "invocation_id": leaf, "fallback": "queue"}
        )
        assert child.is_error and "delegated child" in str(child.content)
        cleared = await client.call_tool(
            "send_to_agent",
            {"mode": "cancel_queue", "invocation_id": lead, "manager_session_id": BOSS},
        )
        assert not cleared.is_error
        lead_session = manager._records[lead].session_id
        token = manager.warm_channel_auth("antigravity", lead_session)
        assert token is not None
        # Asleep: no CLI or account slot is held, the process stays kept, the channel is idle.
        assert lead not in manager.running_cli_ids()
        await _assert_idle(sidecar, token)
        final = _turn(await _finished(rt, lead))
        # Turn 2 of the same fake process: the wake-up resumed the kept process with fresh
        # wake_result_ids enforcement on the reused channel slot.
        assert final["woken"] and final["turn"] == 2
        assert final["env"] == ENV_NAMES
        assert final["calls"][0]["ok"] is True
        assert final["calls"][1]["code"] == "source_result_required"
        assert final["dropbox"] == lead
        leaf_session = manager._records[leaf].session_id
        # A leaf child is never resumed, so it never takes a WarmPool place.
        assert manager.warm_channel_auth("antigravity", leaf_session) is None
        assert ("antigravity", leaf_session) not in manager._pool._entries
        assert manager.warm_channel_auth("antigravity", lead_session) == token


@_POSIX_AGY_CLEAN
@pytest.mark.asyncio
async def test_cancelled_sleeping_parent_is_evicted_and_relay_child_leaves_the_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    _data, work = _setup(tmp_path, monkeypatch, fake_agy, _TREE)
    async with Client(mcp) as client:
        rt = runtimes[-1]
        manager = rt.conversations.manager
        sidecar = rt.conversations.collab.sidecar
        doomed = await _start(
            client, "lead", {"dispatch": [{"target": "leaf", "plan": {"sleep": 30}}]}, work
        )
        await _until(lambda: manager._records[doomed].awaiting_delegates)
        session = manager._records[doomed].session_id
        token = manager.warm_channel_auth("antigravity", session)
        assert token is not None
        assert not (await client.call_tool("cancel", {"id": doomed})).is_error
        result = await _finished(rt, doomed)
        assert result.status is InvocationStatus.CANCELLED
        assert manager.warm_channel_auth("antigravity", session) is None
        assert token not in native_prompts._EPHEMERAL_SECRETS
        assert token not in sidecar._token_to_slot

        relay_plan: dict[str, Any] = {
            "dispatch": [
                {
                    "target": "mid",
                    "plan": {
                        "dispatch": [{"target": "leaf", "plan": {}}],
                        "woken": [["note", "mid woken"]],
                    },
                }
            ],
            "woken": [["note", "lead woken"]],
        }
        lead = await _start(client, "lead", relay_plan, work)
        final = _turn(await _finished(rt, lead))
        assert final["woken"] and final["turn"] == 2
        _assert_channel_ok(final)
        mid = _child(rt, "mid")
        mid_result = _turn(await _finished(rt, mid))
        assert mid_result["woken"] and mid_result["turn"] == 2
        mid_session = manager._records[mid].session_id
        # The relay child woke once on its own process, then left the WarmPool for good.
        assert manager.warm_channel_auth("antigravity", mid_session) is None
        lead_session = manager._records[lead].session_id
        assert manager.warm_channel_auth("antigravity", lead_session) is not None


def _no_refs(*_: object) -> dict[str, object]:
    return {}


@pytest.mark.asyncio
async def test_slot_reuse_needs_an_idle_kept_owner_and_the_same_scope(tmp_path: Path) -> None:
    sidecar = WorkerSidecar(MailDB(tmp_path), data_root=tmp_path, fetch_ref=_no_refs, on_ask=None)
    memory: BotMemoryDirs = (tmp_path / "private", tmp_path / "shared")
    owner = object()
    try:
        env = await sidecar.register(
            invocation_id="inv-1", workspace_id="ws", conversation_id="c", bot_memory=memory
        )
        token = env[ENV_AUTH]
        dropbox = Path(env[ENV_DROPBOX])
        # Still running: a resume cannot take the slot of an active turn.
        busy = await sidecar.register(
            invocation_id="inv-x", workspace_id="ws", conversation_id="c", reuse_token=token
        )
        assert busy[ENV_AUTH] != token
        sidecar.revoke("inv-x")
        sidecar.attach_kept_process(token, owner)
        sidecar.revoke("inv-1")
        assert dropbox.is_dir() and token in native_prompts._EPHEMERAL_SECRETS
        scopes: list[tuple[str, BotMemoryDirs, Path | None]] = [
            ("other", memory, None),
            ("ws", (tmp_path / "elsewhere", None), None),
            ("ws", memory, tmp_path),
        ]
        for workspace, bot_memory, isolated_root in scopes:
            other = await sidecar.register(
                invocation_id="inv-y",
                workspace_id=workspace,
                conversation_id="c",
                bot_memory=bot_memory,
                isolated_root=isolated_root,
                reuse_token=token,
            )
            assert other[ENV_AUTH] != token and other[ENV_DROPBOX] != str(dropbox)
            sidecar.revoke("inv-y")
            assert not Path(other[ENV_DROPBOX]).exists()
        reused = await sidecar.register(
            invocation_id="inv-2",
            workspace_id="ws",
            conversation_id="c",
            bot_memory=memory,
            reuse_token=token,
        )
        assert reused[ENV_AUTH] == token and reused[ENV_DROPBOX] == str(dropbox)
        # A changed launch replaces the kept process mid-turn: its end keeps the active slot.
        sidecar.detach_kept_process(token, owner)
        assert (await sidecar.dispatch_action(None, token, {"action": "note", "body": "n"}))["ok"]
        sidecar.revoke("inv-2")
        assert token not in native_prompts._EPHEMERAL_SECRETS and not dropbox.exists()
    finally:
        await sidecar.close()


@pytest.mark.asyncio
async def test_isolated_channel_is_destroyed_on_revoke(tmp_path: Path) -> None:
    sidecar = WorkerSidecar(
        MailDB(tmp_path / "data"), data_root=tmp_path / "data", fetch_ref=_no_refs
    )
    worktree = tmp_path / "wt"
    worktree.mkdir()
    try:
        env = await sidecar.register(
            invocation_id="inv-iso", workspace_id="ws", conversation_id="c", isolated_root=worktree
        )
        dropbox = Path(env[ENV_DROPBOX])
        assert dropbox == worktree / ".agentnave-mail" / "inv-iso"
        sidecar.revoke("inv-iso")
        assert not dropbox.exists()
        assert env[ENV_AUTH] not in native_prompts._EPHEMERAL_SECRETS
    finally:
        await sidecar.close()


@_POSIX_AGY_CLEAN
@pytest.mark.asyncio
async def test_channel_stays_closed_before_launch_and_during_warm_pool_sampling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    import threading

    data_dir, work = _setup(tmp_path, monkeypatch, fake_agy, {"solo": []})
    sampling_entered = threading.Event()
    sampling_release = threading.Event()
    launch_entered = asyncio.Event()
    launch_release = asyncio.Event()

    async with Client(mcp) as client:
        rt = runtimes[-1]
        manager = rt.conversations.manager
        sidecar = rt.conversations.collab.sidecar

        def blocking_sampler(pids: Any) -> dict[int, int]:
            sampling_entered.set()
            sampling_release.wait(timeout=10.0)
            return {pid: 1024 for pid in pids}

        manager._pool._memory_sampler = blocking_sampler

        # 1) Turn 1 ends -> channel must already return 401 while WarmPool is sampling memory.
        first_id = await _start(client, "solo", {"actions": _ACTIONS}, work)
        await _until(sampling_entered.is_set)
        first_token = sidecar._bindings[first_id].token
        await _assert_idle(sidecar, first_token)
        sampling_release.set()
        first = _turn(await _finished(rt, first_id))
        _assert_channel_ok(first)
        manager._pool._memory_sampler = None

        # 2) Swap the account dir and pause _launch before signature check: old kept process
        #    must still get 401 (never 200) while waiting for _launch to replace it.
        new_home = tmp_path / "clean-agy-2"
        new_home.mkdir()
        acc_path = data_dir / "accounts.json"
        acc_doc = json.loads(acc_path.read_text(encoding="utf-8"))
        acc_doc["accounts"][0]["dir"] = str(new_home)
        acc_path.write_text(json.dumps(acc_doc), encoding="utf-8")

        orig_launch = manager._launch

        async def gated_launch(*args: Any, **kwargs: Any) -> Any:
            launch_entered.set()
            await launch_release.wait()
            return await orig_launch(*args, **kwargs)

        monkeypatch.setattr(manager, "_launch", gated_launch)
        second_id = await _start(
            client, "solo", {"actions": _ACTIONS}, work, session_id=first["sid"]
        )
        await asyncio.wait_for(launch_entered.wait(), timeout=5.0)
        await _assert_idle(sidecar, first_token)
        # Even a File-Drop request dropped by the old kept process between register() and
        # _launch() must be cleared before activate_turn opens the channel for the new process.
        pre_launch_drop = data_dir / "mail-drop" / first["dropbox"] / "inbox" / "prelaunch.json"
        pre_launch_drop.write_text(
            json.dumps({"token": first_token, "payload": {"action": "note", "body": "prelaunch"}}),
            encoding="utf-8",
        )
        launch_release.set()
        second = _turn(await _finished(rt, second_id))
        _assert_channel_ok(second)
        assert second["pid"] != first["pid"]
        assert not pre_launch_drop.exists()
        assert not (
            data_dir / "mail-drop" / first["dropbox"] / "outbox" / "prelaunch.json"
        ).exists()


@pytest.mark.asyncio
async def test_clear_dropbox_blocks_symlink_escape_and_failed_cleanup_forbids_reuse(
    tmp_path: Path,
) -> None:
    import os

    from agentnave.collab.dropbox import clear_dropbox_contents

    sidecar = WorkerSidecar(
        MailDB(tmp_path / "data"), data_root=tmp_path / "data", fetch_ref=_no_refs
    )
    owner = object()
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    try:
        env = await sidecar.register(invocation_id="inv-1", workspace_id="ws", conversation_id="c")
        token = env[ENV_AUTH]
        dropbox = Path(env[ENV_DROPBOX])
        sidecar.attach_kept_process(token, owner)
        sidecar.revoke("inv-1")

        # 1) Replacing inbox with a symlink must return False and never touch outside files.
        if os.name != "nt":
            inbox = dropbox / "inbox"
            inbox.rmdir()
            inbox.symlink_to(outside)
            assert clear_dropbox_contents(dropbox, dropbox.parent) is False
            assert victim.exists()
            inbox.unlink()
            inbox.mkdir(mode=0o700)

        # 2) Unremovable stale file in inbox must refuse slot reuse and mint a clean slot.
        if os.name != "nt" and os.geteuid() != 0:
            inbox = dropbox / "inbox"
            stale = inbox / "stale.json"
            stale.write_text(
                json.dumps({"token": token, "payload": {"action": "note", "body": "stale"}}),
                encoding="utf-8",
            )
            inbox.chmod(0o500)
            try:
                second = await sidecar.register(
                    invocation_id="inv-2",
                    workspace_id="ws",
                    conversation_id="c",
                    reuse_token=token,
                )
            finally:
                inbox.chmod(0o700)
            assert second[ENV_AUTH] != token
            assert second[ENV_DROPBOX] != str(dropbox)
            await asyncio.sleep(0.4)
            assert not (dropbox / "outbox" / "stale.json").exists()
            sidecar.revoke("inv-2")
    finally:
        await sidecar.close()


@pytest.mark.asyncio
async def test_stale_dropbox_poller_does_not_steal_next_turn_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from agentnave.collab import sidecar as sidecar_mod

    sidecar = WorkerSidecar(
        MailDB(tmp_path / "data"), data_root=tmp_path / "data", fetch_ref=_no_refs
    )
    owner = object()
    claim_entered = threading.Event()
    claim_release = threading.Event()
    real_claim = sidecar_mod.claim_dropbox_requests
    first_call = True

    def slow_first_claim(*args: Any, **kwargs: Any) -> Any:
        nonlocal first_call
        if first_call:
            first_call = False
            claim_entered.set()
            claim_release.wait(timeout=10.0)
        return real_claim(*args, **kwargs)

    monkeypatch.setattr(sidecar_mod, "claim_dropbox_requests", slow_first_claim)
    try:
        env1 = await sidecar.register(invocation_id="inv-1", workspace_id="ws", conversation_id="c")
        tok1 = env1[ENV_AUTH]
        sidecar.attach_kept_process(tok1, owner)
        await _until(claim_entered.is_set)
        sidecar.revoke("inv-1")

        # Turn 2 registers while Turn 1's dropbox poller is still blocked in a thread:
        # register must not let Turn 1's poller steal Turn 2's request.
        env2 = await sidecar.register(
            invocation_id="inv-2",
            workspace_id="ws",
            conversation_id="c",
            reuse_token=tok1,
        )
        drop2 = Path(env2[ENV_DROPBOX])
        req_file = drop2 / "inbox" / "req2.json"
        req_file.write_text(
            json.dumps(
                {"token": env2[ENV_AUTH], "payload": {"action": "note", "body": "turn 2 note"}}
            ),
            encoding="utf-8",
        )
        claim_release.set()
        reply_file = drop2 / "outbox" / "req2.json"
        await _until(reply_file.is_file, timeout=5.0)
        reply = json.loads(reply_file.read_text(encoding="utf-8"))
        assert reply.get("ok") is True, reply
        sidecar.revoke("inv-2")
    finally:
        claim_release.set()
        await sidecar.close()


@_POSIX_AGY_CLEAN
@pytest.mark.asyncio
async def test_activate_turn_cleanup_failure_fails_launch_and_evicts_kept_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    from agentnave.collab import sidecar as sidecar_mod

    _data, work = _setup(tmp_path, monkeypatch, fake_agy, {"solo": []})
    async with Client(mcp) as client:
        rt = runtimes[-1]
        manager = rt.conversations.manager
        first_id = await _start(client, "solo", {"actions": _ACTIONS}, work)
        first = _turn(await _finished(rt, first_id))
        _assert_channel_ok(first)
        token = manager.warm_channel_auth("antigravity", first["sid"])
        assert token is not None

        real_clear = sidecar_mod.clear_dropbox_contents
        clear_calls = 0

        def fail_on_activate(dropbox: Path, managed_parent: Path) -> bool:
            nonlocal clear_calls
            clear_calls += 1
            # First call is inside register(); second call is inside activate_turn().
            if clear_calls == 2:
                return False
            return real_clear(dropbox, managed_parent)

        monkeypatch.setattr(sidecar_mod, "clear_dropbox_contents", fail_on_activate)
        second_id = await _start(
            client, "solo", {"actions": _ACTIONS}, work, session_id=first["sid"]
        )
        second_result = await _finished(rt, second_id)
        assert second_result.status is InvocationStatus.FAILED
        assert second_result.error is not None and second_result.error.code == "launch_error"
        assert manager.warm_channel_auth("antigravity", first["sid"]) is None
        assert token not in native_prompts._EPHEMERAL_SECRETS


@pytest.mark.asyncio
async def test_cancelled_register_keeps_dropbox_lock_until_clear_thread_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from agentnave.collab import sidecar as sidecar_mod

    sidecar = WorkerSidecar(
        MailDB(tmp_path / "data"), data_root=tmp_path / "data", fetch_ref=_no_refs
    )
    owner = object()
    clear_entered = threading.Event()
    clear_release = threading.Event()
    real_clear = sidecar_mod.clear_dropbox_contents
    block_next = False

    def gated_clear(dropbox: Path, managed_parent: Path) -> bool:
        nonlocal block_next
        if block_next:
            block_next = False
            clear_entered.set()
            clear_release.wait(timeout=10.0)
        return real_clear(dropbox, managed_parent)

    monkeypatch.setattr(sidecar_mod, "clear_dropbox_contents", gated_clear)
    try:
        env1 = await sidecar.register(invocation_id="inv-1", workspace_id="ws", conversation_id="c")
        tok1 = env1[ENV_AUTH]
        sidecar.attach_kept_process(tok1, owner)
        sidecar.revoke("inv-1")

        # Start a reuse register(), cancel it while clear_dropbox_contents is still running in
        # its worker thread, and ensure a concurrent next register() cannot reuse the same slot
        # while the old cleanup thread is still active.
        block_next = True
        cancelled_reg = asyncio.create_task(
            sidecar.register(
                invocation_id="inv-cancelled",
                workspace_id="ws",
                conversation_id="c",
                reuse_token=tok1,
            )
        )
        await _until(clear_entered.is_set)
        cancelled_reg.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled_reg
        assert not sidecar.restart_safe()

        env2 = await sidecar.register(
            invocation_id="inv-2",
            workspace_id="ws",
            conversation_id="c",
            reuse_token=tok1,
        )
        assert env2[ENV_AUTH] != tok1
        assert env2[ENV_DROPBOX] != env1[ENV_DROPBOX]
        sidecar.revoke("inv-2")

        # Even if the kept process ends while the old cleanup thread is still active, a new turn
        # with the exact same invocation_id must not reuse the clearing directory, and the old
        # directory is removed once the cleanup thread exits.
        sidecar.detach_kept_process(tok1, owner)
        assert not sidecar.restart_safe()
        env3 = await sidecar.register(
            invocation_id="inv-1",
            workspace_id="ws",
            conversation_id="c",
        )
        assert env3[ENV_DROPBOX] != env1[ENV_DROPBOX]
        drop3 = Path(env3[ENV_DROPBOX])
        (drop3 / "inbox" / "fresh.json").write_text(
            json.dumps({"token": env3[ENV_AUTH], "payload": {"action": "note", "body": "ok"}}),
            encoding="utf-8",
        )
        clear_release.set()
        await _until(sidecar.restart_safe, timeout=5.0)
        assert not Path(env1[ENV_DROPBOX]).exists()
        reply3 = drop3 / "outbox" / "fresh.json"
        await _until(reply3.is_file, timeout=5.0)
        assert json.loads(reply3.read_text(encoding="utf-8")).get("ok") is True
        sidecar.revoke("inv-1")
    finally:
        clear_release.set()
        await sidecar.close()


@_POSIX_AGY_CLEAN
@pytest.mark.asyncio
async def test_memory_import_and_dream_and_non_channel_keep_warm_false_skip_warm_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    from agentnave.models import InvocationRequest

    data_dir, work = _setup(tmp_path, monkeypatch, fake_agy, {"solo": []})
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    monkeypatch.setattr(mcp_runtime, "orchestration_mode", _meetings_mode)
    async with Client(mcp) as client:
        rt = runtimes[-1]
        manager = rt.conversations.manager

        # 1) One-shot start_import and start_dream must never keep processes in WarmPool.
        imp = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "start_import",
                        "bot": "solo",
                        "raw_text": "- prefers concise replies",
                        "wait": True,
                        "manager_session_id": BOSS,
                    },
                )
            ).structured_content
        )
        refused = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": imp["invocation_id"],
                "mode": "cancel_queue",
                "manager_session_id": BOSS,
            },
        )
        assert refused.is_error and "only accepts invocations from start_bot" in str(
            refused.content
        )
        assert (await _finished(rt, str(imp["invocation_id"]))).status is InvocationStatus.SUCCEEDED
        assert len(manager._pool) == 0

        dream = _payload(
            (
                await client.call_tool(
                    "bot_memory_action",
                    {
                        "action": "start_dream",
                        "bot": "solo",
                        "wait": True,
                        "manager_session_id": BOSS,
                    },
                )
            ).structured_content
        )
        assert (
            await _finished(rt, str(dream["invocation_id"]))
        ).status is InvocationStatus.SUCCEEDED
        assert len(manager._pool) == 0
        mail_drop = data_dir / "mail-drop"
        assert not mail_drop.exists() or list(mail_drop.iterdir()) == []

        # 2) Unified _launch_prepared_task propagates keep_warm=False even without a worker channel.
        plain_req = InvocationRequest(
            provider="antigravity",
            prompt=_plan({"actions": []}),
            cwd=work,
            provider_options={"model": "gemini-3-flash"},
            read_only=True,
            account="agy-clean",
        )
        started = rt.conversations.start_task(
            plain_req,
            "plain no-warm",
            None,
            manager_session_id=BOSS,
            access="read",
            keep_warm=False,
        )
        refused = await client.call_tool(
            "send_to_agent",
            {
                "invocation_id": started.invocation_id,
                "mode": "cancel_queue",
                "manager_session_id": BOSS,
            },
        )
        assert refused.is_error and "only accepts invocations from start_bot" in str(
            refused.content
        )
        plain_result = await _finished(rt, started.invocation_id)
        assert plain_result.status is InvocationStatus.SUCCEEDED
        assert len(manager._pool) == 0


def test_cleanup_invocation_dropbox_dir_fd_handles_symlinks_and_readonly_subdirs(
    tmp_path: Path,
) -> None:
    from agentnave.collab.dropbox import cleanup_invocation_dropbox, ensure_dropbox_dir

    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("safe", encoding="utf-8")

    dropbox, parent = ensure_dropbox_dir(
        data_root=tmp_path / "data", invocation_id="inv-clean", isolated_root=None
    )
    nested = dropbox / "inbox" / "ro-sub"
    nested.mkdir()
    ro_file = nested / "file.txt"
    ro_file.write_text("x", encoding="utf-8")
    if os.name != "nt":
        (nested / "escape-link").symlink_to(outside)
        (dropbox / "outbox").rmdir()
        (dropbox / "outbox").symlink_to(outside)
    os.chmod(ro_file, 0o444)
    if os.name != "nt":
        os.chmod(nested, 0o500)
        os.chmod(dropbox / "inbox", 0o500)

    try:
        assert cleanup_invocation_dropbox(dropbox, parent) is True
        assert not dropbox.exists()
        assert victim.read_text(encoding="utf-8") == "safe"
    finally:
        if os.name != "nt":
            for p in (dropbox / "inbox", nested):
                if p.exists():
                    os.chmod(p, 0o700)


@pytest.mark.asyncio
async def test_inflight_dropbox_write_holds_lock_and_revoke_clears_idle_outbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from agentnave.collab import sidecar as sidecar_mod

    sidecar = WorkerSidecar(
        MailDB(tmp_path / "data"), data_root=tmp_path / "data", fetch_ref=_no_refs
    )
    owner = object()
    write_entered = threading.Event()
    write_release = threading.Event()
    real_write = sidecar_mod.write_dropbox_response
    block_first = True

    def gated_write(*args: Any, **kwargs: Any) -> bool:
        nonlocal block_first
        if block_first:
            block_first = False
            write_entered.set()
            write_release.wait(timeout=10.0)
        return real_write(*args, **kwargs)

    monkeypatch.setattr(sidecar_mod, "write_dropbox_response", gated_write)
    try:
        env1 = await sidecar.register(invocation_id="inv-1", workspace_id="ws", conversation_id="c")
        tok1 = env1[ENV_AUTH]
        drop1 = Path(env1[ENV_DROPBOX])
        sidecar.attach_kept_process(tok1, owner)
        (drop1 / "inbox" / "req1.json").write_text(
            json.dumps({"token": tok1, "payload": {"action": "note", "body": "turn 1"}}),
            encoding="utf-8",
        )
        await _until(write_entered.is_set, timeout=5.0)
        # Revoke while Turn 1's response writer still holds dropbox_lock in a worker thread.
        sidecar.revoke("inv-1")
        assert not sidecar.restart_safe()

        # A concurrent Turn 2 cannot overlap with the in-flight writer thread on drop1.
        env2 = await sidecar.register(
            invocation_id="inv-2", workspace_id="ws", conversation_id="c", reuse_token=tok1
        )
        assert env2[ENV_AUTH] != tok1 and env2[ENV_DROPBOX] != str(drop1)
        sidecar.revoke("inv-2")

        # Once Turn 1's blocked writer finishes, the deferred idle cleaner wipes its stale outbox.
        write_release.set()
        await _until(lambda: not (drop1 / "outbox" / "req1.json").exists(), timeout=5.0)
        await _until(sidecar.restart_safe, timeout=5.0)
    finally:
        write_release.set()
        await sidecar.close()


@_POSIX_AGY_CLEAN
@pytest.mark.asyncio
async def test_pause_turn_closes_pending_ask_and_refuses_reply_during_warm_sampling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_agy: str,
    runtimes: list[mcp_runtime.Runtime],
) -> None:
    import threading

    _data, work = _setup(tmp_path, monkeypatch, fake_agy, {"solo": []})
    sampling_entered = threading.Event()
    sampling_release = threading.Event()
    close_entered = threading.Event()
    close_release = threading.Event()

    async with Client(mcp) as client:
        rt = runtimes[-1]
        manager = rt.conversations.manager
        mail_db = rt.conversations.collab.mail_db
        real_close_asks = mail_db.close_pending_asks

        def gated_close_asks(invocation_id: str) -> int:
            close_entered.set()
            close_release.wait(timeout=10.0)
            return real_close_asks(invocation_id)

        monkeypatch.setattr(mail_db, "close_pending_asks", gated_close_asks)

        def blocking_sampler(pids: Any) -> dict[int, int]:
            sampling_entered.set()
            sampling_release.wait(timeout=10.0)
            return {pid: 1024 for pid in pids}

        manager._pool._memory_sampler = blocking_sampler
        ask_id = ""
        try:
            inv_id = await _start(
                client, "solo", {"actions": [["ask", "--no-wait", "need input?"]]}, work
            )
            await _until(sampling_entered.is_set, timeout=5.0)
            await _until(close_entered.is_set, timeout=5.0)
            asks = mail_db.pending_asks(inv_id)
            assert len(asks) == 1
            ask_id = asks[0].id
            reply = await client.call_tool(
                "send_to_agent",
                {
                    "invocation_id": inv_id,
                    "mode": "reply",
                    "ask_id": ask_id,
                    "message": "late answer",
                    "manager_session_id": BOSS,
                },
            )
            assert reply.is_error
            # Late reply is rejected and lazily self-heals the stale DB row to closed.
            row_before = mail_db.get_mail(ask_id)
            assert row_before is not None and row_before.status == "closed"
        finally:
            close_release.set()
            sampling_release.set()
            manager._pool._memory_sampler = None
        await _finished(rt, inv_id)
        await _until(
            lambda: (row := mail_db.get_mail(ask_id)) is not None and row.status == "closed",
            timeout=5.0,
        )


@pytest.mark.asyncio
async def test_same_id_reregister_waits_for_prior_ask_close_and_tracks_restart_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    db = MailDB(tmp_path / "data")
    sidecar = WorkerSidecar(db, data_root=tmp_path / "data", fetch_ref=_no_refs)
    close_entered = threading.Event()
    close_release = threading.Event()
    real_close = db.close_pending_asks
    block_first = True

    def gated_close(inv_id: str) -> int:
        nonlocal block_first
        if block_first:
            block_first = False
            close_entered.set()
            close_release.wait(timeout=10.0)
        return real_close(inv_id)

    monkeypatch.setattr(db, "close_pending_asks", gated_close)
    try:
        env1 = await sidecar.register(
            invocation_id="inv-parent", workspace_id="ws", conversation_id="c"
        )
        ask1 = await sidecar.dispatch_action(
            "inv-parent",
            env1[ENV_AUTH],
            {"action": "ask", "question": "turn 1?", "wait_reply": False},
        )
        ask1_id = str(ask1["ask_id"])
        assert sidecar.accepts_ask_reply("inv-parent", ask1_id)
        sidecar.revoke("inv-parent")
        assert not sidecar.restart_safe()
        assert not sidecar.accepts_ask_reply("inv-parent", ask1_id)
        await _until(close_entered.is_set, timeout=5.0)

        # Waking up with the same invocation_id must wait for Turn 1's ask close to complete.
        reg2 = asyncio.create_task(
            sidecar.register(invocation_id="inv-parent", workspace_id="ws", conversation_id="c")
        )
        await asyncio.sleep(0.05)
        assert not reg2.done()

        close_release.set()
        env2 = await reg2
        # Even after Turn 2 wakes up with the same invocation_id, Turn 1's ask is never replyable.
        assert not sidecar.accepts_ask_reply("inv-parent", ask1_id)
        ask2 = await sidecar.dispatch_action(
            "inv-parent",
            env2[ENV_AUTH],
            {"action": "ask", "question": "turn 2?", "wait_reply": False},
        )
        ask2_id = str(ask2["ask_id"])
        row1 = db.get_mail(ask1_id)
        row2 = db.get_mail(ask2_id)
        assert row1 is not None and row1.status == "closed"
        assert row2 is not None and row2.status == "pending"
        assert not sidecar.accepts_ask_reply("inv-parent", ask1_id)
        assert sidecar.accepts_ask_reply("inv-parent", ask2_id)
        sidecar.revoke("inv-parent")
        await _until(sidecar.restart_safe, timeout=5.0)
    finally:
        close_release.set()
        await sidecar.close()


@pytest.mark.asyncio
async def test_pause_and_revoke_back_to_back_retries_and_blocks_stale_ask_even_on_db_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from agentnave.collab import sidecar as sidecar_mod

    db = MailDB(tmp_path / "data")
    sidecar = WorkerSidecar(db, data_root=tmp_path / "data", fetch_ref=_no_refs)
    real_close = db.close_pending_asks
    attempts = 0
    always_fail = False

    def flaky_close(inv_id: str) -> int:
        nonlocal attempts
        attempts += 1
        if always_fail or attempts == 1:
            raise RuntimeError("transient sqlite lock")
        return real_close(inv_id)

    monkeypatch.setattr(db, "close_pending_asks", flaky_close)
    claim_entered = threading.Event()
    claim_release = threading.Event()
    real_claim = sidecar_mod.claim_dropbox_requests
    block_claim = False

    def gated_claim(*args: Any, **kwargs: Any) -> Any:
        nonlocal block_claim
        if block_claim:
            block_claim = False
            claim_entered.set()
            claim_release.wait(timeout=10.0)
        return real_claim(*args, **kwargs)

    monkeypatch.setattr(sidecar_mod, "claim_dropbox_requests", gated_claim)
    owner = object()
    try:
        # 1) Back-to-back pause_turn() + revoke() before first DB attempt still retries once and
        #    closes SQLite when attempt #1 hits a transient lock.
        env1 = await sidecar.register(
            invocation_id="inv-retry", workspace_id="ws", conversation_id="c"
        )
        ask1 = await sidecar.dispatch_action(
            "inv-retry",
            env1[ENV_AUTH],
            {"action": "ask", "question": "retry?", "wait_reply": False},
        )
        ask1_id = str(ask1["ask_id"])
        sidecar.pause_turn("inv-retry")
        sidecar.revoke("inv-retry")
        assert not sidecar.accepts_ask_reply("inv-retry", ask1_id)
        await _until(lambda: attempts == 2 and sidecar.restart_safe(), timeout=5.0)
        assert db.pending_asks("inv-retry") == []

        # 2) Even if DB close fails permanently, a woken Turn 2 with the same invocation_id
        #    cannot accept replies to Turn 1's stale ask_id, only to Turn 2's own ask_id.
        always_fail = True
        env_p1 = await sidecar.register(
            invocation_id="inv-wake", workspace_id="ws", conversation_id="c"
        )
        stale_ask = await sidecar.dispatch_action(
            "inv-wake",
            env_p1[ENV_AUTH],
            {"action": "ask", "question": "old turn?", "wait_reply": False},
        )
        stale_id = str(stale_ask["ask_id"])
        sidecar.pause_turn("inv-wake")
        sidecar.revoke("inv-wake")
        await _until(sidecar.restart_safe, timeout=5.0)
        assert len(db.pending_asks("inv-wake")) == 1
        assert not sidecar.accepts_ask_reply("inv-wake", stale_id)

        env_p2 = await sidecar.register(
            invocation_id="inv-wake", workspace_id="ws", conversation_id="c"
        )
        fresh_ask = await sidecar.dispatch_action(
            "inv-wake",
            env_p2[ENV_AUTH],
            {"action": "ask", "question": "new turn?", "wait_reply": False},
        )
        fresh_id = str(fresh_ask["ask_id"])
        assert not sidecar.accepts_ask_reply("inv-wake", stale_id)
        assert sidecar.accepts_ask_reply("inv-wake", fresh_id)
        always_fail = False
        sidecar.revoke("inv-wake")
        await _until(sidecar.restart_safe, timeout=5.0)

        # 3) V3: revoke() while poller holds dropbox_lock marks restart_safe=False immediately.
        block_claim = True
        env2 = await sidecar.register(
            invocation_id="inv-poll", workspace_id="ws", conversation_id="c"
        )
        sidecar.attach_kept_process(env2[ENV_AUTH], owner)
        await _until(claim_entered.is_set, timeout=5.0)
        sidecar.revoke("inv-poll")
        assert not sidecar.restart_safe()
        claim_release.set()
        await _until(sidecar.restart_safe, timeout=5.0)
    finally:
        claim_release.set()
        await sidecar.close()


@pytest.mark.asyncio
async def test_early_reply_before_insert_mail_returns_and_pending_asks_filters_stale_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager, WorkerAskNotice
    from agentnave.mcp_runtime import _pending_worker_asks, update_payload
    from agentnave.mcp_tasks import _drop_stale_worker_asks
    from agentnave.models import InvocationRequest

    manager = InvocationManager()
    conversations = Conversations(manager, tmp_path / "data")
    sidecar = conversations.collab.sidecar
    db = conversations.collab.mail_db
    committed = threading.Event()
    release_insert = threading.Event()
    orig_insert = db.insert_mail
    inserted_id: list[str] = []

    def paused_after_commit(**kwargs: Any) -> Any:
        row = orig_insert(**kwargs)
        inserted_id.append(row.id)
        committed.set()
        release_insert.wait(timeout=10.0)
        return row

    monkeypatch.setattr(db, "insert_mail", paused_after_commit)
    try:
        # 1) V4: Boss replies right after SQLite commit before _handle_ask resumes from to_thread.
        env = await sidecar.register(
            invocation_id="inv-fast", workspace_id="ws", conversation_id="c"
        )
        ask_task = asyncio.create_task(
            sidecar.dispatch_action(
                "inv-fast",
                env[ENV_AUTH],
                {
                    "action": "ask",
                    "question": "fast?",
                    "wait_reply": True,
                    "timeout_seconds": 5,
                },
            )
        )
        await _until(committed.is_set, timeout=5.0)
        ask_id = inserted_id[0]
        assert sidecar.accepts_ask_reply("inv-fast", ask_id)
        db.reply_ask(ask_id, "instant answer", "boss")
        sidecar.deliver_ask_reply("inv-fast", ask_id, "instant answer")
        release_insert.set()
        res = await asyncio.wait_for(ask_task, timeout=5.0)
        assert res == {"ok": True, "ask_id": ask_id, "status": "replied", "reply": "instant answer"}
        assert sidecar._bindings["inv-fast"].pending_ask_slots == 0

        # V6: Same early-reply window with wait_reply=False reports status='replied' accurately.
        committed.clear()
        release_insert.clear()
        inserted_id.clear()
        nowait_task = asyncio.create_task(
            sidecar.dispatch_action(
                "inv-fast",
                env[ENV_AUTH],
                {"action": "ask", "question": "no-wait?", "wait_reply": False},
            )
        )
        await _until(committed.is_set, timeout=5.0)
        nowait_id = inserted_id[0]
        db.reply_ask(nowait_id, "no-wait early", "boss")
        sidecar.deliver_ask_reply("inv-fast", nowait_id, "no-wait early")
        release_insert.set()
        nowait_res = await asyncio.wait_for(nowait_task, timeout=5.0)
        assert nowait_res == {
            "ok": True,
            "ask_id": nowait_id,
            "status": "replied",
            "reply": "no-wait early",
        }
        sidecar.revoke("inv-fast")

        # 2) V5: _pending_worker_asks, update_payload, and _drop_stale_worker_asks never emit
        #    worker_ask_pending or stale asks after a turn closes.
        monkeypatch.setattr(db, "insert_mail", orig_insert)

        def fail_close(_inv_id: str) -> int:
            raise RuntimeError("db locked")

        monkeypatch.setattr(db, "close_pending_asks", fail_close)
        env1 = await sidecar.register(
            invocation_id="inv-v5", workspace_id="ws", conversation_id="c"
        )
        old = await sidecar.dispatch_action(
            "inv-v5", env1[ENV_AUTH], {"action": "ask", "question": "old?", "wait_reply": False}
        )
        old_id = str(old["ask_id"])
        stale_notice = WorkerAskNotice(
            ask_id=old_id, question="old?", context=None, created_at="2026-01-01T00:00:00Z"
        )
        from agentnave.core import _InvocationRecord

        manager._records["inv-v5"] = _InvocationRecord(
            InvocationRequest("antigravity", "p", tmp_path),
            health_root=None,
            start_seq=1,
            session_id="s-v5",
        )
        sidecar.pause_turn("inv-v5")
        sidecar.revoke("inv-v5")
        await _until(sidecar.restart_safe, timeout=5.0)
        assert _pending_worker_asks(conversations, "inv-v5", leading=stale_notice) == []
        assert _drop_stale_worker_asks(conversations, {"inv-v5": stale_notice}) == {}
        stale_payload = update_payload(manager, conversations, "inv-v5", stale_notice)
        assert stale_payload["reason"] == "wait_elapsed"
        assert "worker_asks" not in stale_payload

        env2 = await sidecar.register(
            invocation_id="inv-v5", workspace_id="ws", conversation_id="c"
        )
        fresh = await sidecar.dispatch_action(
            "inv-v5", env2[ENV_AUTH], {"action": "ask", "question": "new?", "wait_reply": False}
        )
        fresh_id = str(fresh["ask_id"])
        visible = _pending_worker_asks(conversations, "inv-v5", leading=stale_notice)
        assert [item["ask_id"] for item in visible] == [fresh_id]
        assert _drop_stale_worker_asks(conversations, {"inv-v5": stale_notice}) == {}
        fresh_notice = WorkerAskNotice(
            ask_id=fresh_id, question="new?", context=None, created_at="2026-01-01T00:00:01Z"
        )
        assert _drop_stale_worker_asks(conversations, {"inv-v5": fresh_notice}) == {
            "inv-v5": fresh_notice
        }
        fresh_payload = update_payload(manager, conversations, "inv-v5", fresh_notice)
        assert fresh_payload["reason"] == "worker_ask_pending"
        assert [item["ask_id"] for item in fresh_payload.get("worker_asks", [])] == [fresh_id]
        sidecar.revoke("inv-v5")
    finally:
        release_insert.set()
        await manager.shutdown()
        await conversations.close()
