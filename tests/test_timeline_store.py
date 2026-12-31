from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import BinaryIO

import pytest

from agentnave import timeline_store
from agentnave.adapters import get_adapter
from agentnave.locks import remove_timeline_dir
from agentnave.native_prompts import register_ephemeral_secret, unregister_ephemeral_secret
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


@pytest.mark.parametrize(
    "head,tail,expected",
    [
        ("prefix aa:", "12345678 done", "prefix **** done"),
        ("prefix sec:sec:", "12345678 done", "prefix **** done"),
        ("prefix env$abc:", "12345678 done", "prefix **** done"),
        ("prefix ephemeral abc:", "12345678 done", "prefix **** done"),
        ("prefix line one\n", "line two done", "prefix **** done"),
        ('prefix escaped\\"', "key! done", "prefix **** done"),
        ("https://admin:super$secret", "@example.com ok", "https://****@example.com ok"),
        ("Use Bearer ", "abcdefgh12345\nDone reading files.", "Use ****\nDone reading files."),
        ("Set password ", "= s3cr3t\nNext step works", "Set ****\nNext step works"),
        ("LONG_ENV_VAR_NAME ", "= secret\n后续正文", "****\n后续正文"),
        ('{\n  "password":\n', '    "s3cr3t123"\n}', '{\n  "password":\n    "****"\n}'),
        ('"api_key":\n', "  sk_custom_12345\n", '"api_key":\n  ****\n'),
        ('{\\"token\\":\n', '\\"s3cr3t123\\"}', '{\\"token\\":\n\\"****\\"}'),
        ("password\n", "= s3cr3t\nok", "password\n= ****\nok"),
        ("Authorization: Bearer\n", "abcd12\nDone", "****\n****\nDone"),
        ("Authorization: Basic\r\n", "abcd12\r\nDone", "****\n****\r\nDone"),
        ("-----BEGIN PRIVATE KEY-----\nabc\n", "-----END PRIVATE KEY-----\nOK", "****\nOK"),
    ],
)
async def test_stream_redaction_never_commits_an_ambiguous_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head: str, tail: str, expected: str
) -> None:
    secrets = ("aa:12345678", "sec:sec:12345678", "line one\nline two", 'escaped"key!')
    monkeypatch.setenv("TEST_TIMELINE_TOKEN", "env$abc:12345678")
    ephemeral = "ephemeral abc:12345678"
    register_ephemeral_secret(ephemeral)
    stream = timeline_store.TimelineStream(Task("c", "t", "pi"))
    try:
        for chunk in (head, tail):
            assert stream.flush(
                tmp_path, [Update("assistant", "msg", "append", data={"text": chunk})], secrets
            )
            partial = "".join(str(e["data"]["text"]) for e in read(tmp_path))
            assert expected.startswith(partial)
        assert stream.flush(tmp_path, [Update("tool")], secrets)
        assert "".join(str(e["data"].get("text", "")) for e in read(tmp_path)) == expected
    finally:
        unregister_ephemeral_secret(ephemeral)
        if stream.file:
            stream.file.close()


async def test_long_stream_does_not_exhaust_buffer_or_report_a_false_gap(tmp_path: Path) -> None:
    stream = timeline_store.TimelineStream(Task("c", "t", "codex"))
    part = "x" * 2000 + "\n"
    try:
        for _ in range(80):
            assert stream.flush(
                tmp_path, [Update("assistant", "m", "append", data={"text": part})], ()
            )
        assert stream.flush(
            tmp_path,
            [
                Update("assistant", "m", "finish", data={"text": part * 80}),
                Update("tool", "a", "finish", "succeeded"),
                Update("phase", data={"phase": "finished"}),
            ],
            (),
        )
        rows = read(tmp_path)
        assert not any(e["kind"] == "gap" for e in rows)
        assert "".join(str(e["data"].get("text", "")) for e in rows) == part * 80
        assert [e["kind"] for e in rows[-2:]] == ["tool", "phase"]
    finally:
        if stream.file:
            stream.file.close()


async def test_large_completion_does_not_close_the_writer(tmp_path: Path) -> None:
    store = Timelines(tmp_path)
    writer = store.bind("test", Task("c", "t", "pi"))
    part = "内容 " * 2000 + "\n"
    path = tmp_path / "timelines/c/t.jsonl"
    for number in range(12):
        writer.emit(Update("assistant", "msg", "append", data={"text": part}))
        async with asyncio.timeout(5):
            while not path.exists() or path.read_bytes().count("内".encode()) < (number + 1) * 2000:
                await asyncio.sleep(0.01)
    writer.emit(Update("assistant", "msg", "finish", data={"text": part * 12}))
    writer.emit(Update("tool", "a", "finish", "succeeded"))
    await store.close()
    rows = read(tmp_path)
    assert rows[-2]["kind"] == "tool" and rows[-1]["data"]["phase"] == "finished"
    assert not any(e["kind"] == "gap" for e in rows)
    assert "".join(str(e["data"].get("text", "")) for e in rows) == part * 12


async def test_codebuddy_activity_preview_cannot_replace_a_complete_stream(tmp_path: Path) -> None:
    store = Timelines(tmp_path)
    writer = store.bind("run", Task("c", "t", "codebuddy"))
    adapter = get_adapter("codebuddy")
    text = "START_" + "A" * 1500 + "_END"
    messages: list[dict[str, object]] = [
        {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": part}}}
        for part in (text[:800], text[800:])
    ]
    messages.append({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    for event in messages:
        for update in adapter.timeline(event, adapter.activity(event)):
            writer.emit(update)
    await store.close()
    body = ""
    for row in read(tmp_path):
        if row["kind"] == "assistant":
            body = (body if row["op"] == "append" else "") + str(row["data"]["text"])
    assert body == text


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


async def test_deepseek_standalone_finish_over_line_limit_is_masked_and_chunked(
    tmp_path: Path,
) -> None:
    store = Timelines(tmp_path)
    writer = store.bind("ds", Task("c", "t", "deepseek"))
    adapter = get_adapter("deepseek")
    secret_tail = "supersecretvalue987654321"
    # Over 16 KiB UTF-8 (> LINE_LIMIT) with a credential crossing the 1000-char tail cut.
    raw = "中文" * 3500 + f"\nAPI_KEY={secret_tail}\n" + "x" * 990
    event: dict[str, object] = {"type": "text", "text": raw}
    for update in adapter.timeline(event, adapter.activity(event)):
        writer.emit(update)
    await store.close()
    rows = read(tmp_path)
    assert not any(e["kind"] == "gap" for e in rows)
    body = "".join(str(e["data"].get("text", "")) for e in rows if e["kind"] == "assistant")
    assert secret_tail not in body
    assert body.startswith("中文" * 100) and body.endswith("x" * 990)
    assert "****" in body
    assert rows[-1]["data"] == {"phase": "finished"}


async def test_oversized_standalone_finish_records_gap_without_closing_writer(
    tmp_path: Path,
) -> None:
    store = Timelines(tmp_path)
    writer = store.bind("ds", Task("c", "t", "deepseek"))
    adapter = get_adapter("deepseek")
    huge: dict[str, object] = {"type": "text", "text": "x" * 160_000}
    for update in adapter.timeline(huge, adapter.activity(huge)):
        writer.emit(update)
    writer.emit(Update("tool", "a", "finish", "succeeded"))
    await store.close()
    rows = read(tmp_path)
    assert any(e["kind"] == "gap" and e["data"] == {"reason": "truncated"} for e in rows)
    assert not any(e["kind"] == "gap" and e["data"] == {"reason": "overflow"} for e in rows)
    assert rows[-2]["kind"] == "tool"
    assert rows[-1]["data"] == {"phase": "finished"}


async def test_interleaved_phase_or_tool_does_not_duplicate_large_finish(
    tmp_path: Path,
) -> None:
    store = Timelines(tmp_path)
    writer = store.bind("cx", Task("c", "t", "codex"))
    text = "a" * 24_000
    writer.emit(Update("assistant", "m", "append", data={"text": text}))
    writer.emit(Update("phase", state="running", data={"phase": "processing_updates"}))
    writer.emit(Update("assistant", "m", "finish", data={"text": text}))
    await store.close()
    rows = read(tmp_path)
    body = "".join(str(e["data"].get("text", "")) for e in rows if e["kind"] == "assistant")
    assert len(body) == len(text)
    assert rows[-1]["data"] == {"phase": "finished"}
