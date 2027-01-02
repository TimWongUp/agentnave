from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from agentnave import views
from agentnave.core import READ_ONLY_INSTRUCTIONS, TASK_SEPARATOR, InvocationManager
from agentnave.db import SCHEMA_VERSION, Database
from agentnave.group import (
    _PREAMBLE,  # pyright: ignore[reportPrivateUsage]
    ENTRIES_HEADER,
    Groups,
    GroupSeat,
    Round,
    SeatRun,
    _is_pass_reply,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.isolated import CreatedIsolation, IsolatedDirs, IsolationLease
from agentnave.locks import lock_file
from agentnave.models import (
    InvocationRequest,
    InvocationResult,
    InvocationStatus,
)
from agentnave.retention import cleanup
from agentnave.store import (
    BOT_ROOM_HOST,
    Conversation,
    EntryRecord,
    RoundRecord,
    SeatRecord,
    SeatRunRecord,
    TaskRecord,
)
from agentnave.task_isolation import hold_from_created


class _FakeManager:
    def __init__(self) -> None:
        self.requests: dict[str, InvocationRequest] = {}
        self.results: dict[str, asyncio.Future[InvocationResult]] = {}

    def start(self, request: InvocationRequest, **_kwargs: object) -> str:
        invocation_id = str(len(self.requests) + 1)
        self.requests[invocation_id] = request
        self.results[invocation_id] = asyncio.get_running_loop().create_future()
        return invocation_id

    async def wait_for_update(
        self, invocation_id: str, timeout_seconds: float
    ) -> InvocationResult | None:
        future = asyncio.shield(self.results[invocation_id])
        done, _ = await asyncio.wait((future,), timeout=timeout_seconds)
        return future.result() if future in done else None

    async def cancel(self, invocation_id: str) -> InvocationResult:
        self.finish(invocation_id, InvocationStatus.CANCELLED, output="")
        return await self.results[invocation_id]

    def finish(
        self,
        invocation_id: str,
        status: InvocationStatus = InvocationStatus.SUCCEEDED,
        output: str = "ok",
        *,
        session_id: str | None = None,
    ) -> None:
        request = self.requests[invocation_id]
        resolved_session = (
            session_id or f"session-{invocation_id}"
            if status is InvocationStatus.SUCCEEDED
            else request.session_id
        )
        future = self.results[invocation_id]
        if not future.done():
            future.set_result(
                InvocationResult(
                    status,
                    request.provider,
                    output,
                    resolved_session,
                    1,
                    None,
                )
            )


class _ReviewGroups(Groups):
    def __init__(self, manager: InvocationManager, isolated: IsolatedDirs) -> None:
        super().__init__(manager, isolated)
        self.approved_inputs: list[list[str]] = []

    def _holds_answers(self, round_: Round) -> bool:
        return True

    async def _approve(self, round_: Round, runs: list[SeatRun]) -> set[str]:
        seat_ids = [run.seat_id for run in runs]
        self.approved_inputs.append(seat_ids)
        return set(seat_ids)


async def _settle(groups: Groups, round_id: str) -> Round:
    round_, _ = await groups.wait(round_id, 2)
    assert round_.finished
    return round_


def test_prepare_places_bot_context_after_task_and_extra_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / ("claude.cmd" if os.name == "nt" else "claude")
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    manager = InvocationManager()
    prepared = manager.prepare(
        InvocationRequest(
            "claude",
            "user message",
            tmp_path,
            read_only=True,
            extra_instructions="Extra rule.",
            bot_context="Persona: Analyst\nMemory: Prefers concise replies.",
        )
    )
    assert prepared.stdin is not None
    body, prefix = prepared.stdin.decode("utf-8").split(TASK_SEPARATOR, 1)
    assert body == "user message"
    assert prefix.index(READ_ONLY_INSTRUCTIONS) < prefix.index("Extra rule.")
    assert prefix.index("Extra rule.") < prefix.index("Persona: Analyst")
    assert prefix.endswith("Memory: Prefers concise replies.")

    blank = manager.prepare(
        InvocationRequest(
            "claude",
            "user message",
            tmp_path,
            extra_instructions="Extra rule.",
            bot_context="   \n  ",
        )
    )
    assert blank.stdin is not None
    blank_prefix = blank.stdin.decode("utf-8").split(TASK_SEPARATOR, 1)[1]
    assert blank_prefix.endswith("Extra rule.")


def test_isolation_hold_preserves_bot_context_when_overwriting_extra_instructions(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    lease_path = tmp_path / "lease"
    lease = IsolationLease("iso-1", lease_path, lock_file(lease_path, "test"))
    try:
        created = CreatedIsolation(
            id="iso-1",
            worktree_path=worktree,
            execution_cwd=worktree,
            branch="agentnave/iso-1",
            branch_ref="refs/heads/agentnave/iso-1",
            main_root=tmp_path,
            repo_common_dir=tmp_path / ".git",
            base_oid="abc123",
            warnings=(),
            lease=lease,
        )
        request = InvocationRequest(
            "claude",
            "do work",
            tmp_path,
            extra_instructions="Caller instructions",
            bot_context="Persona: Bot One",
        )
        hold = hold_from_created(request, created)
        assert hold.request.cwd == worktree.resolve()
        assert hold.request.extra_instructions != "Caller instructions"
        assert hold.request.bot_context == "Persona: Bot One"
    finally:
        lease.release()


def test_store_fields_are_backwards_compatible_and_schema_version_unchanged(
    tmp_path: Path,
) -> None:
    assert SCHEMA_VERSION == 6

    legacy_seat = SeatRecord.model_validate({"id": "a", "provider": "claude", "cwd": str(tmp_path)})
    assert legacy_seat.bot is None

    legacy_run = SeatRunRecord.model_validate({"seat_id": "a", "status": "succeeded"})
    assert legacy_run.skipped is False

    legacy_task = TaskRecord.model_validate(
        {
            "id": "t1",
            "provider": "claude",
            "model": "m",
            "cwd": str(tmp_path),
            "prompt": "hi",
            "time": "2026-01-01T00:00:00Z",
        }
    )
    assert legacy_task.bot is None

    db = Database(tmp_path)
    try:
        conv = Conversation(
            id="room-1",
            title="Bot Room",
            kind="show",
            host=BOT_ROOM_HOST,
            cwd=str(tmp_path),
            review=True,
            seats=[
                SeatRecord(id="a", provider="claude", cwd=str(tmp_path), bot="bot-a"),
            ],
            rounds=[
                RoundRecord(
                    id="r1",
                    number=1,
                    order="parallel",
                    status="finished",
                    seats=[
                        SeatRunRecord(
                            seat_id="a",
                            status="succeeded",
                            output="[PASS]",
                            skipped=True,
                        )
                    ],
                )
            ],
        )
        conv.recover()
        assert conv.rounds[0].seats[0].review is None
        added = conv.commit_ended(conv.rounds[0])
        assert added == []
        assert conv.entries == []

        db.save(None, conv, None)
        loaded, _ = db.load("room-1")
        assert loaded.host == BOT_ROOM_HOST
        assert loaded.seats[0].bot == "bot-a"
        assert loaded.rounds[0].seats[0].skipped is True
    finally:
        db.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("[PASS]", True),
        ("  [pass]\n", True),
        ("`[PASS]`", True),
        ("```[Pass]```", True),
        ("```\n  [PASS]  \n```", True),
        ("[PASS] nothing to add", False),
        ("I choose [PASS]", False),
        ("```text\n[PASS]\n```", False),
        ("", False),
        ("``", False),
    ],
)
def test_is_pass_reply_matches_only_marker_with_optional_whitespace_or_backticks(
    raw: str, expected: bool
) -> None:
    assert _is_pass_reply(raw) is expected


@pytest.mark.asyncio
async def test_group_pass_skips_entries_advances_cursor_and_passes_bot_context(
    tmp_path: Path,
) -> None:
    manager = _FakeManager()
    groups = Groups(cast(InvocationManager, manager), IsolatedDirs(tmp_path / "isolated"))
    group = groups.open(
        tmp_path,
        [
            GroupSeat(
                "a",
                "claude",
                {"model": "m"},
                tmp_path,
                bot_id="bot-a",
                bot_context="Persona A",
            ),
            GroupSeat(
                "b",
                "claude",
                {"model": "m"},
                tmp_path,
                bot_id="bot-b",
                bot_context="Persona B",
            ),
        ],
    )

    first = groups.run(
        group.id,
        ["a", "b"],
        "parallel",
        "Check status",
        {},
        allow_pass=True,
        speaker_label="Tim",
    )
    req_a1 = manager.requests["1"]
    req_b1 = manager.requests["2"]
    assert req_a1.bot_context == "Persona A"
    assert req_b1.bot_context == "Persona B"
    assert "led by Tim" in req_a1.prompt
    assert not req_a1.prompt.startswith(_PREAMBLE)
    assert "If you have nothing to add this round, output only `[PASS]`." in req_a1.prompt
    assert "wrap-up round" not in req_a1.prompt

    manager.finish("1", output="  `[pass]`\n", session_id="sess-a-1")
    manager.finish("2", output="All systems healthy.", session_id="sess-b-1")
    await _settle(groups, first.id)

    assert first.runs[0].skipped is True
    assert first.runs[1].skipped is False
    assert [(e.kind, e.seat_id, e.text) for e in group.entries] == [
        ("task", None, "Check status"),
        ("answer", "b", "All systems healthy."),
    ]
    assert group.states["a"].session_id == "sess-a-1"
    assert group.states["a"].cursor == 1  # snapshot of round 1 task entry

    second = groups.run(
        group.id,
        ["a"],
        "serial",
        "Wrap up",
        {},
        allow_pass=True,
        is_winding_down=True,
        speaker_label="Tim",
    )
    req_a2 = manager.requests["3"]
    assert req_a2.session_id == "sess-a-1"
    assert req_a2.bot_context == "Persona A"
    assert "Current speaker: Tim" in req_a2.prompt
    assert "If you have nothing to add this round, output only `[PASS]`." in req_a2.prompt
    assert (
        "This is the wrap-up round; summarize concisely without opening new topics."
        in req_a2.prompt
    )

    entries_start = req_a2.prompt.index(ENTRIES_HEADER) + len(ENTRIES_HEADER)
    entries_end = req_a2.prompt.index("\n\nIf you have nothing to add this round")
    delivered = cast(list[dict[str, object]], json.loads(req_a2.prompt[entries_start:entries_end]))
    assert [(item["kind"], item.get("text")) for item in delivered] == [
        ("answer", "All systems healthy."),
        ("task", "Wrap up"),
    ]

    manager.finish("3", output="Final summary.")
    await _settle(groups, second.id)
    assert second.runs[0].skipped is False


@pytest.mark.asyncio
async def test_single_seat_bot_room_multiturn_and_allow_pass_false(tmp_path: Path) -> None:
    manager = _FakeManager()
    groups = Groups(cast(InvocationManager, manager), IsolatedDirs(tmp_path / "isolated"))
    group = groups.open(
        tmp_path,
        [
            GroupSeat(
                "solo", "claude", {"model": "m"}, tmp_path, bot_id="bot-solo", bot_context="Solo"
            )
        ],
    )

    r1 = groups.run(group.id, ["solo"], "parallel", "Turn 1", {}, allow_pass=True)
    manager.finish("1", output="[PASS]", session_id="solo-s1")
    await _settle(groups, r1.id)
    assert r1.runs[0].skipped is True
    assert group.states["solo"].session_id == "solo-s1"

    r2 = groups.run(group.id, ["solo"], "serial", "Turn 2", {}, allow_pass=False)
    assert manager.requests["2"].session_id == "solo-s1"
    assert manager.requests["2"].bot_context == "Solo"
    # With allow_pass=False, literal "[PASS]" is committed as a regular answer.
    manager.finish("2", output="[PASS]", session_id="solo-s2")
    await _settle(groups, r2.id)
    assert r2.runs[0].skipped is False
    assert [(e.kind, e.seat_id, e.text) for e in group.entries] == [
        ("task", None, "Turn 1"),
        ("task", None, "Turn 2"),
        ("answer", "solo", "[PASS]"),
    ]


@pytest.mark.asyncio
async def test_pass_reply_is_excluded_from_review_barrier(tmp_path: Path) -> None:
    manager = _FakeManager()
    groups = _ReviewGroups(cast(InvocationManager, manager), IsolatedDirs(tmp_path / "isolated"))
    group = groups.open(
        tmp_path,
        [
            GroupSeat("a", "claude", {"model": "m"}, tmp_path),
            GroupSeat("b", "claude", {"model": "m"}, tmp_path),
        ],
    )
    round_ = groups.run(group.id, ["a", "b"], "parallel", "Q", {}, allow_pass=True)
    manager.finish("1", output="[PASS]")
    manager.finish("2", output="Real answer")
    await _settle(groups, round_.id)
    assert groups.approved_inputs == [["b"]]
    assert round_.runs[0].skipped is True
    assert [(e.kind, e.seat_id) for e in group.entries] == [("task", None), ("answer", "b")]


def test_views_hide_skipped_runs_and_preserve_bot_fields(tmp_path: Path) -> None:
    show_state = Conversation(
        id="room-view",
        title="Bot Room",
        kind="show",
        host=BOT_ROOM_HOST,
        cwd=str(tmp_path),
        seats=[
            SeatRecord(id="a", provider="claude", cwd=str(tmp_path), bot="bot-alpha"),
            SeatRecord(id="b", provider="claude", cwd=str(tmp_path), bot="bot-beta"),
        ],
        entries=[
            EntryRecord(round=1, kind="task", text="hello", time="2026-10-15T00:00:00Z"),
            EntryRecord(
                round=1, kind="answer", seat="b", text="world", time="2026-10-15T00:00:02Z"
            ),
        ],
        rounds=[
            RoundRecord(
                id="r1",
                number=1,
                order="parallel",
                status="finished",
                seats=[
                    SeatRunRecord(
                        seat_id="a",
                        status="succeeded",
                        output="[PASS]",
                        review="private",
                        skipped=True,
                        finished="2026-10-15T00:00:01Z",
                    ),
                    SeatRunRecord(
                        seat_id="b",
                        status="succeeded",
                        output="world",
                        committed=True,
                        finished="2026-10-15T00:00:02Z",
                    ),
                ],
            )
        ],
    )
    snap = views.snapshot(show_state)
    director = cast(dict[str, object], snap["director"])
    assert [seat["bot"] for seat in cast(list[dict[str, object]], director["seats"])] == [
        "bot-alpha",
        "bot-beta",
    ]
    round_seats = cast(list[dict[str, object]], cast(dict[str, object], director["round"])["seats"])
    assert round_seats[0]["skipped"] is True
    assert round_seats[0]["output"] is None
    assert director["private_messages"] == []

    tl = views.timeline(show_state, include_private=True, include_pending=True)
    assert [seat["bot"] for seat in cast(list[dict[str, object]], tl["seats"])] == [
        "bot-alpha",
        "bot-beta",
    ]
    assert [m["kind"] for m in cast(list[dict[str, object]], tl["messages"])] == ["task", "answer"]

    task_state = Conversation(
        id="task-view",
        title="Bot Task",
        kind="task",
        host=BOT_ROOM_HOST,
        tasks=[
            TaskRecord(
                id="t1",
                provider="claude",
                model="m",
                cwd=str(tmp_path),
                prompt="hi",
                status="succeeded",
                output="done",
                time="2026-10-15T00:00:00Z",
                bot="bot-worker",
            )
        ],
    )
    task_snap = cast(dict[str, object], views.snapshot(task_state)["director"])
    assert cast(list[dict[str, object]], task_snap["tasks"])[0]["bot"] == "bot-worker"
    task_tl = views.timeline(task_state)
    assert cast(list[dict[str, object]], task_tl["tasks"])[0]["bot"] == "bot-worker"


def test_retention_cleanup_deletes_expired_normal_workspaces_but_keeps_bot_rooms(
    tmp_path: Path,
) -> None:
    (tmp_path / "settings.json").write_text(
        json.dumps({"version": 1, "history_retention_days": 30}), encoding="utf-8"
    )
    old_time = "2020-01-01T00:00:00+00:00"
    now_ts = datetime(2026, 11, 3, tzinfo=UTC).timestamp()
    normal_ws = "s-" + "1" * 32
    bot_ws = "s-" + "2" * 32
    empty_bot_ws = "s-" + "3" * 32

    db = Database(tmp_path)
    try:
        db.save(
            None,
            Conversation(
                id="old-normal",
                title="Normal",
                kind="task",
                created=old_time,
                host="claude",
                manager_session=normal_ws,
            ),
            json.dumps({"summary": {"updated": old_time, "status": "succeeded"}}).encode(),
        )
        db.save(
            None,
            Conversation(
                id="old-bot-room",
                title="Long-lived Bot Room",
                kind="show",
                created=old_time,
                host=BOT_ROOM_HOST,
                manager_session=bot_ws,
            ),
            json.dumps({"summary": {"updated": old_time, "status": "idle"}}).encode(),
        )
    finally:
        db.close()

    with sqlite3.connect(tmp_path / "agentnave.db") as conn:
        conn.execute(
            "INSERT INTO workspaces (id, owner, owner_host, pending, title) VALUES (?, ?, ?, 0, 'Bot WS')",
            (empty_bot_ws, empty_bot_ws, BOT_ROOM_HOST),
        )

    assert cleanup(tmp_path, now=now_ts) == 1
    with sqlite3.connect(tmp_path / "agentnave.db") as conn:
        conv_ids = [r[0] for r in conn.execute("SELECT id FROM conversations ORDER BY id")]
        ws_ids = [r[0] for r in conn.execute("SELECT id FROM workspaces ORDER BY id")]
    assert conv_ids == ["old-bot-room"]
    assert empty_bot_ws in ws_ids


@pytest.mark.asyncio
async def test_parallel_pass_marks_skipped_immediately_before_peer_finishes(tmp_path: Path) -> None:
    manager = _FakeManager()
    groups = Groups(cast(InvocationManager, manager), IsolatedDirs(tmp_path))
    seats = [
        GroupSeat("alpha", "claude", {}, tmp_path, role="架构师", bot_id="alpha"),
        GroupSeat("beta", "claude", {}, tmp_path, role="运营", bot_id="beta"),
    ]
    group = groups.open(tmp_path, seats, "g-pass-immediate")
    round_ = groups.run(
        group.id,
        ["alpha", "beta"],
        "parallel",
        "讨论",
        {},
        allow_pass=True,
        speaker_label="user",
    )
    beta_run = next(run for run in round_.runs if run.seat_id == "beta")
    alpha_run = next(run for run in round_.runs if run.seat_id == "alpha")
    assert beta_run.invocation_id is not None and alpha_run.invocation_id is not None

    manager.finish(beta_run.invocation_id, output="[PASS]")
    # Let the event loop process beta's finish while alpha is still running.
    await asyncio.sleep(0.05)
    assert beta_run.status == "succeeded"
    assert beta_run.skipped is True
    assert alpha_run.status == "running"

    manager.finish(alpha_run.invocation_id, output="架构方案")
    await _settle(groups, round_.id)
    assert beta_run.skipped is True
    assert [e.seat_id for e in group.entries if e.kind == "answer"] == ["alpha"]
