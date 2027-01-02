"""Regression tests for Phase 1 transition update guard (ADR-0153)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from agentnave import (
    mcp_bots,
    mcp_collab,
    mcp_dispatch,
    mcp_rounds,
    mcp_score,
    mcp_tasks,
    relay,
    update_guard,
)
from agentnave.bot_memory import BotMemoryScope
from agentnave.mcp_dispatch import StartTask


def _write_guard(
    root: Path,
    *,
    state: str = "draining",
    target_version: str = "1.20.0",
    app_version: str = "1.19.0",
    pid: int | None = None,
    started_ms: int | None = None,
    updated_ms: int | None = None,
) -> Path:
    now = time.time_ns() // 1_000_000
    payload = {
        "version": 1,
        "state": state,
        "target_version": target_version,
        "app_version": app_version,
        "pid": os.getpid() if pid is None else pid,
        "started_ms": now if started_ms is None else started_ms,
        "updated_ms": now if updated_ms is None else updated_ms,
    }
    path = root / update_guard.GUARD_FILENAME
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_read_active_guard_handles_fresh_stale_and_service_upgraded(tmp_path: Path) -> None:
    assert update_guard.read_active_guard(tmp_path) is None

    _write_guard(tmp_path, state="draining")
    active = update_guard.read_active_guard(tmp_path)
    assert active is not None
    assert active.state == "draining"

    # Stale timestamp in draining must not lock permanently.
    stale_ms = (time.time_ns() // 1_000_000) - update_guard.DRAINING_STALE_MS - 5_000
    _write_guard(tmp_path, state="draining", updated_ms=stale_ms)
    assert update_guard.read_active_guard(tmp_path) is None

    # Dead PID in draining must not lock permanently.
    _write_guard(tmp_path, state="draining", pid=999_999_999)
    assert update_guard.read_active_guard(tmp_path) is None

    # service_upgraded persists across tray restarts even if the old tray PID is gone.
    _write_guard(tmp_path, state="service_upgraded", pid=999_999_999, updated_ms=stale_ms)
    upgraded = update_guard.read_active_guard(tmp_path)
    assert upgraded is not None
    assert upgraded.state == "service_upgraded"

    # Corrupt file fails open (never locks permanently).
    (tmp_path / update_guard.GUARD_FILENAME).write_text("{bad json", encoding="utf-8")
    assert update_guard.read_active_guard(tmp_path) is None


class _FakeCollab:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def send_to_agent(self, **kwargs: Any) -> dict[str, object]:
        self.calls.append((str(kwargs["invocation_id"]), str(kwargs["mode"])))
        return {"ok": True, "mode": kwargs["mode"]}


def _fake_ctx(root: Path, collab: _FakeCollab | None = None) -> Any:
    conversations = SimpleNamespace(root=root, collab=collab or _FakeCollab())
    lifespan = SimpleNamespace(
        conversations=conversations,
        refresh_inbox=lambda: None,
    )
    return SimpleNamespace(request_context=SimpleNamespace(lifespan_context=lifespan))


@pytest.mark.asyncio
async def test_guard_blocks_new_work_and_preserves_reply_and_cancel_queue(tmp_path: Path) -> None:
    _write_guard(tmp_path, state="draining", target_version="1.20.0")
    collab = _FakeCollab()
    ctx = _fake_ctx(tmp_path, collab)

    with pytest.raises(ToolError, match="starting or resuming a task is paused"):
        await mcp_dispatch.start_agent(
            tasks=[StartTask(prompt="hi", cwd=str(tmp_path))],
            ctx=ctx,
        )

    with pytest.raises(ToolError, match="starting or resuming a specialist is paused"):
        await mcp_bots.start_bot(bot="editor", prompt="hi", cwd=str(tmp_path), ctx=ctx)

    with pytest.raises(ToolError, match="starting or continuing a meeting is paused"):
        await mcp_rounds.run_round(prompt="hi", title="t", ctx=ctx)

    with pytest.raises(ToolError, match="starting batch scoring is paused"):
        await mcp_score.score(
            title="check",
            items=[],
            checks={},
            rules={},
            ctx=ctx,
        )

    with pytest.raises(ToolError, match="sending queued or steer messages is paused"):
        await mcp_collab.send_to_agent(
            invocation_id="inv-1",
            mode="queue",
            manager_session_id="sess-1",
            message="next",
            ctx=ctx,
        )

    with pytest.raises(ToolError, match="sending queued or steer messages is paused"):
        await mcp_collab.send_to_agent(
            invocation_id="inv-1",
            mode="steer",
            manager_session_id="sess-1",
            message="redirect",
            ctx=ctx,
        )

    # Reply to worker ask and cancel_queue remain allowed during update guard.
    reply_res = await mcp_collab.send_to_agent(
        invocation_id="inv-1",
        mode="reply",
        manager_session_id="sess-1",
        message="yes",
        ask_id="ask-1",
        ctx=ctx,
    )
    assert reply_res["ok"] is True
    cancel_res = await mcp_collab.send_to_agent(
        invocation_id="inv-1",
        mode="cancel_queue",
        manager_session_id="sess-1",
        ctx=ctx,
    )
    assert cancel_res["ok"] is True
    assert collab.calls == [("inv-1", "reply"), ("inv-1", "cancel_queue")]


@pytest.mark.asyncio
async def test_list_invocations_reports_structured_blockers() -> None:
    listing_running = SimpleNamespace(
        invocation_id="inv-run",
        provider="codex",
        cwd=Path("/tmp"),
        status=None,
        elapsed_ms=100,
        events_seen=True,
        phase=SimpleNamespace(value="running"),
        result_read=False,
        session_id=None,
        error=None,
    )
    listing_unread = SimpleNamespace(
        invocation_id="inv-done",
        provider="claude",
        cwd=Path("/tmp"),
        status=SimpleNamespace(value="succeeded"),
        elapsed_ms=200,
        events_seen=True,
        phase=None,
        result_read=False,
        session_id="s-1",
        error=None,
    )

    def _pending_prompts(inv_id: str) -> list[object]:
        return [object()] if inv_id == "inv-run" else []

    def _has_active_asks(inv_id: str) -> bool:
        return inv_id == "inv-run"

    manager = SimpleNamespace(
        list_invocations=lambda: [listing_running, listing_unread],
        pending_prompts=_pending_prompts,
        restart_safe=lambda: True,
    )
    collab = SimpleNamespace(
        sidecar=SimpleNamespace(has_active_asks=_has_active_asks),
        queue=SimpleNamespace(restart_safe=lambda: False),
    )
    record = SimpleNamespace(state=SimpleNamespace(pending_review=lambda: True))
    conversations = SimpleNamespace(
        collab=collab,
        records={"g1": record},
        isolated=SimpleNamespace(restart_safe=lambda: True),
        restart_safe=lambda: False,
    )
    lifespan = SimpleNamespace(
        manager=manager,
        conversations=conversations,
        retention=SimpleNamespace(restart_safe=lambda: True),
        wait_tasks=SimpleNamespace(restart_safe=lambda: True),
        scores=SimpleNamespace(restart_safe=lambda: False),
        dreams=SimpleNamespace(restart_safe=lambda: False),
    )
    ctx = cast(Any, SimpleNamespace(request_context=SimpleNamespace(lifespan_context=lifespan)))
    payload = await mcp_tasks.list_invocations(ctx=ctx)
    assert payload["restart_safe"] is False
    kinds = {item["kind"] for item in payload.get("blockers", [])}
    assert kinds == {
        "pending_prompt",
        "pending_ask",
        "queued_turn",
        "running_invocation",
        "unread_result",
        "pending_review",
        "score_task",
        "dream_run",
    }


def test_relay_probe_activity_publishes_verified_state(tmp_path: Path) -> None:
    r = object.__new__(relay.Relay)
    r.host = "codex"
    r.host_app = "codex"
    r.follow = None
    r.update_failed = False
    r.host_tools_hash = "abc"
    r.tasks_declared = {"yes": 0, "no": 0}
    r.runtime_version = "1.19.0"
    r.runtime_tools_hash = "abc"
    r.dispatched = False
    r.bosses = []
    r.started_ms = 1
    r.connection_path = tmp_path / "connections" / f"{os.getpid()}-test.json"
    r.guard_path = tmp_path / update_guard.GUARD_FILENAME
    r.connection_written = None
    r._traffic_seq = 0  # pyright: ignore[reportPrivateUsage]
    r.activity = None
    r.lock = relay.threading.Lock()
    r.connection_lock = relay.threading.Lock()
    r.closing = relay.threading.Event()
    r.stopped = relay.threading.Event()
    r.initialize = {"method": "initialize"}
    r.initialized = b"{}\n"
    r.envelope = None
    r.host_pending = set()
    r.child_pending = set()
    r.child = cast(Any, object())

    def fake_ask(_child: Any, _method: str, _params: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": {
                "structuredContent": {
                    "restart_safe": True,
                    "bots_version": 2,
                    "invocations": [],
                }
            }
        }

    r._ask = fake_ask  # type: ignore[method-assign]
    r._probe_activity()  # pyright: ignore[reportPrivateUsage]
    r._publish_connection()  # pyright: ignore[reportPrivateUsage]

    saved = json.loads(r.connection_path.read_text(encoding="utf-8"))
    assert saved["activity"]["verified"] is True
    assert saved["activity"]["restart_safe"] is True
    assert saved["activity"]["in_flight"] == 0
    assert saved["activity"]["checked_ms"] > 0
    assert saved["activity"]["bots_version"] == 2
    assert type(saved["activity"]["bots_version"]) is int

    # Non-integer or missing bots_version is never fabricated or coerced into activity.
    for bad_version in (None, True, "2", 2.0, 0):

        def fake_ask_bad(
            _child: Any,
            _method: str,
            _params: dict[str, Any],
            value: object = bad_version,
        ) -> dict[str, Any]:
            body: dict[str, Any] = {"restart_safe": True, "invocations": []}
            if value is not None:
                body["bots_version"] = value
            return {"result": {"structuredContent": body}}

        r._ask = fake_ask_bad  # type: ignore[method-assign]
        r._probe_activity()  # pyright: ignore[reportPrivateUsage]
        assert r.activity is not None
        assert "bots_version" not in r.activity

    # Probe records timestamp before asking and detects mid-probe traffic changes.
    def fake_ask_with_traffic(_child: Any, _method: str, _params: dict[str, Any]) -> dict[str, Any]:
        time.sleep(0.02)
        r._traffic_seq += 1  # pyright: ignore[reportPrivateUsage]
        return {
            "result": {
                "structuredContent": {
                    "restart_safe": True,
                    "invocations": [],
                }
            }
        }

    r._ask = fake_ask_with_traffic  # type: ignore[method-assign]
    r._probe_activity()  # pyright: ignore[reportPrivateUsage]
    after_ms = time.time_ns() // 1_000_000
    assert r.activity is not None
    assert r.activity["checked_ms"] < after_ms
    assert r.activity["restart_safe"] is False
    probe_blockers = cast(list[dict[str, Any]], r.activity["blockers"])
    assert any(b["kind"] == "in_flight_request" for b in probe_blockers)


def test_guard_allow_draining_and_symlink_rejection(tmp_path: Path) -> None:
    _write_guard(tmp_path, state="draining", target_version="1.20.0")
    update_guard.ensure_new_work_allowed(tmp_path, action="发起 Bot 房间发言", allow_draining=True)

    _write_guard(tmp_path, state="service_upgraded", target_version="1.20.0")
    with pytest.raises(update_guard.UpdateGuardError, match="local service upgraded"):
        update_guard.ensure_new_work_allowed(
            tmp_path, action="posting in a bot room", allow_draining=True
        )

    # Symlink update-guard.json is refused with clear guidance instead of silently bypassed.
    (tmp_path / update_guard.GUARD_FILENAME).unlink()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    try:
        (tmp_path / update_guard.GUARD_FILENAME).symlink_to(outside)
    except OSError:
        return
    with pytest.raises(update_guard.UpdateGuardError, match="symlink"):
        update_guard.ensure_new_work_allowed(tmp_path, action="starting a worker")

    # Symlink data_root itself is also refused consistently with the tray.
    real_root = tmp_path / "real_root"
    real_root.mkdir()
    link_root = tmp_path / "link_root"
    try:
        link_root.symlink_to(real_root, target_is_directory=True)
    except OSError:
        return
    with pytest.raises(update_guard.UpdateGuardError, match="symlink"):
        update_guard.ensure_new_work_allowed(link_root, action="starting a worker")


@pytest.mark.asyncio
async def test_guard_blocks_save_profile_while_allowing_memory_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1 regression: save_profile honors update-guard.json while overview/recall stay readable."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    bot_dir = tmp_path / "bots" / "editor"
    bot_dir.mkdir(parents=True)
    profile_path = bot_dir / "PROFILE.md"
    profile_path.write_text("# Profile\n- initial note\n", encoding="utf-8")
    (bot_dir / "logs").mkdir()
    (bot_dir / "logs" / "2026-12.md").write_text(
        "- [2026-12-01] [f-1234abcd] initial fact\n", encoding="utf-8"
    )

    (data_dir / "bots.json").write_text(
        json.dumps(
            {
                "version": 2,
                "bots": [
                    {
                        "id": "editor",
                        "name": "编辑",
                        "description": "文档编辑",
                        "dir": str(bot_dir),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data_dir))

    def _bot_memory_dirs(cfg: Any, include_general: bool = True) -> BotMemoryScope:
        _ = include_general
        return BotMemoryScope(cfg.local_dir(), None)

    conversations = SimpleNamespace(
        root=data_dir,
        collab=_FakeCollab(),
        bot_memory_dirs=_bot_memory_dirs,
    )
    ctx: Any = SimpleNamespace(
        request_context=SimpleNamespace(
            lifespan_context=SimpleNamespace(
                conversations=conversations, refresh_inbox=lambda: None
            )
        )
    )

    overview = await mcp_bots.bot_memory_action("overview", bot="editor", ctx=ctx)
    profile_sha = str(overview["profile_sha"])

    # Active draining guard blocks save_profile without modifying PROFILE.md.
    _write_guard(data_dir, state="draining", target_version="1.20.0")
    with pytest.raises(ToolError, match="saving specialist profile is paused"):
        await mcp_bots.bot_memory_action(
            "save_profile",
            bot="editor",
            new_profile="# Profile\n- blocked edit\n",
            expected_profile_sha=profile_sha,
            ctx=ctx,
        )
    assert profile_path.read_text(encoding="utf-8") == "# Profile\n- initial note\n"

    # Active service_upgraded guard also blocks save_profile.
    _write_guard(data_dir, state="service_upgraded", target_version="1.20.0")
    with pytest.raises(ToolError, match="local service upgraded"):
        await mcp_bots.bot_memory_action(
            "save_profile",
            bot="editor",
            new_profile="# Profile\n- blocked edit 2\n",
            expected_profile_sha=profile_sha,
            ctx=ctx,
        )
    assert profile_path.read_text(encoding="utf-8") == "# Profile\n- initial note\n"

    # Read-only memory actions remain allowed during active update guard.
    overview_during = await mcp_bots.bot_memory_action("overview", bot="editor", ctx=ctx)
    assert overview_during["profile_sha"] == profile_sha
    recall_during = await mcp_bots.bot_memory_action(
        "recall", bot="editor", query="initial", ctx=ctx
    )
    assert recall_during["matches"]

    # Clearing the guard restores save_profile.
    (data_dir / update_guard.GUARD_FILENAME).unlink()
    saved = await mcp_bots.bot_memory_action(
        "save_profile",
        bot="editor",
        new_profile="# Profile\n- saved after guard\n",
        expected_profile_sha=profile_sha,
        ctx=ctx,
    )
    assert saved["profile_sha"] != profile_sha
    assert profile_path.read_text(encoding="utf-8") == "# Profile\n- saved after guard\n"
