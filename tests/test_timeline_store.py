from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import BinaryIO

import pytest

from agentnave import timeline_store
from agentnave.locks import remove_timeline_dir
from agentnave.timeline import Task, TimelineEvent, Update
from agentnave.timeline_store import LINE_LIMIT, Timelines

pytestmark = pytest.mark.asyncio


def read(root: Path, task: str = "t") -> list[TimelineEvent]:
    lines = (root / "timelines" / "c" / f"{task}.jsonl").read_bytes().splitlines(keepends=True)
    assert all(line.endswith(b"\n") and len(line) <= LINE_LIMIT for line in lines)
    events: list[TimelineEvent] = [json.loads(line) for line in lines]
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    assert all(event["task_id"] == task for event in events)
    return events


async def test_inflight_flush_prevents_restart_even_on_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    original = timeline_store.open_timeline

    def slow(root: Path, task: Task) -> BinaryIO:
        entered.set()
        assert release.wait(10)
        return original(root, task)

    monkeypatch.setattr(timeline_store, "open_timeline", slow)
    store = Timelines(tmp_path)
    writer = store.bind("handle", Task("c", "t", "pi"))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        closing = asyncio.create_task(store.drain("handle"))
        await asyncio.sleep(0)
        closing.cancel()
        await asyncio.sleep(0)
        assert not closing.done() and not store.restart_safe()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    await store.close()
    assert store.restart_safe() and read(tmp_path)[-1]["data"]["phase"] == "finished"
    assert remove_timeline_dir(tmp_path, "c")
    writer.emit(Update("tool"))
    await writer.close()
    assert not (tmp_path / "timelines/c").exists()


async def test_redaction_across_real_flushes_and_turns(tmp_path: Path) -> None:
    store = Timelines(tmp_path)
    first = store.bind("same", Task("c", "t", "codex"))
    secret = "live-credential-sample"
    first.emit(Update("assistant", "m", "append", data={"text": "信息 " + secret[:10]}), (secret,))
    path = tmp_path / "timelines/c/t.jsonl"
    async with asyncio.timeout(5):
        while not path.exists() or "信息".encode() not in path.read_bytes():
            await asyncio.sleep(0.02)
    assert secret[:10].encode() not in path.read_bytes()
    first.emit(Update("assistant", "m", "append", data={"text": secret[10:] + "\n收到"}))
    store.phase("same", "waiting_children", 1)
    await store.drain("same")
    second = store.bind("same", Task("c", "next", "codex", 2))
    first.emit(Update("error"))
    second.emit(Update("assistant", "m", "finish", data={"text": "下一轮"}))
    await store.close()
    events = read(tmp_path)
    assert (
        "".join(str(e["data"]["text"]) for e in events if e["kind"] == "assistant")
        == "信息 ****\n收到"
    )
    assert events[-2]["data"] == {"phase": "waiting_children", "pending_asks": 1}
    assert all(e["turn_index"] == 2 for e in read(tmp_path, "next"))
    assert store.restart_safe()


async def test_file_and_buffer_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = Timelines(tmp_path)
    monkeypatch.setattr(timeline_store, "FILE_LIMIT", 8192)
    writer = store.bind("one", Task("c", "t", "pi"))
    writer.emit(Update("assistant", data={"text": "长" * LINE_LIMIT}))
    for i in range(100):
        writer.emit(Update("tool", str(i)))
    await store.drain("one")
    events = read(tmp_path)
    assert events[1]["data"] == {"reason": "truncated"}
    assert events[-1]["data"] == {"reason": "file_limit"}
    assert (tmp_path / "timelines/c/t.jsonl").stat().st_size <= 8192
    writer = store.bind("two", Task("c", "full", "pi"))
    writer.emit(Update("assistant", data={"text": "x" * 200000}))
    await store.close()
    assert read(tmp_path, "full")[-1]["data"] == {"reason": "overflow"}


async def test_burst_coalesces_before_queue_limit(tmp_path: Path) -> None:
    store = Timelines(tmp_path)
    writer = store.bind("run", Task("c", "t", "codex"))
    for _ in range(10_000):
        writer.emit(Update("assistant", "m", "append", data={"text": "词 "}))
    writer.emit(Update("tool", "a", "finish", "succeeded"))
    await store.close()
    events = read(tmp_path)
    assert len(events) < 20
    assert "".join(str(e["data"].get("text", "")) for e in events) == "词 " * 10_000
    assert events[-2]["kind"] == "tool"
    assert all(e["kind"] != "gap" for e in events)


async def test_disk_error_and_untrusted_path(tmp_path: Path) -> None:
    store = Timelines(tmp_path)
    (tmp_path / "timelines").write_bytes(b"occupied")
    store.bind("one", Task("c", "t", "pi"))
    await store.close()
    assert store.restart_safe()
    assert (tmp_path / "timelines").read_bytes() == b"occupied"
    (tmp_path / "timelines").unlink()
    store.bind("two", Task("../outside", "t", "pi"))
    await store.close()
    assert not (tmp_path / "timelines").exists()
