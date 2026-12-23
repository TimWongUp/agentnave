"""One bounded append stream per task, drained under the conversation writer's lock."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import stat
import time
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from agentnave.json_text import json_text
from agentnave.threaded import to_thread_uninterrupted, wait_uninterrupted
from agentnave.timeline import Task, Update, public_text

LINE_LIMIT = 16 * 1024
FILE_LIMIT = 8 * 1024 * 1024
_BUFFER_LIMIT = 128 * 1024
_FLUSH = 4096
_INTERVAL = 0.25
# A token split across flushes must not become two apparently harmless strings on disk.
_OPEN_WORD = re.compile(r"[a-zA-Z0-9_.~+/@%=-]+")


def open_timeline(root: Path, task: Task) -> BinaryIO:
    directory = root / "timelines"
    for key in (task.conversation_id, task.task_id):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key) or re.fullmatch(
            r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", key
        ):
            raise ValueError("invalid timeline identity")
    for path in (directory, directory / task.conversation_id):
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise OSError("invalid timeline directory")
    file = directory / task.conversation_id / f"{task.task_id}.jsonl"
    # Never reopen a name after initial creation (including after deletion).
    return open(file, "xb", opener=lambda name, flags: os.open(name, flags, 0o600))


class _Stream:
    """Only accessed by the single flushing coroutine's sequential thread jobs."""

    def __init__(self, task: Task) -> None:
        self.task = task
        self.file: BinaryIO | None = None
        self.seq = 0
        self.size = 0
        self.text = ""
        self.sent = 0
        self.item = ""
        self.thinking: tuple[str, float] | None = None
        self.secrets: tuple[str, ...] = ()

    def _encode(self, update: Update) -> bytes:
        event = self.task.event(self.seq + 1, update, self.secrets)
        return (json_text(event) + "\n").encode()

    def _append(self, update: Update) -> bool:
        assert self.file is not None
        line = self._encode(update)
        if len(line) > LINE_LIMIT:
            line = self._encode(Update("gap", data={"reason": "truncated"}))
        full = self.size + len(line) > FILE_LIMIT - 1024
        if full:
            line = self._encode(Update("gap", data={"reason": "file_limit"}))
        self.file.write(line)
        self.seq += 1
        self.size += len(line)
        return not full

    def _text(self, *, final: bool) -> bool:
        if not self.text:
            return True
        safe = public_text(self.text, self.secrets)
        if not final:
            # Hold an unfinished credential and any partial explicit secret across timer ticks.
            match = _OPEN_WORD.match(safe[::-1])
            if match:
                safe = safe[: -match.end()]
            for secret in self.secrets:
                if (
                    len(secret) >= 8
                    and (offset := safe.rfind(secret[0], max(0, len(safe) - len(secret)))) >= 0
                    and secret.startswith(safe[offset:])
                ):
                    safe = safe[:offset]
        while self.sent < len(safe):
            part = safe[self.sent : self.sent + 2000]
            if not self._append(
                Update("assistant", self.item, "append", "running", {"text": part})
            ):
                return False
            self.sent += len(part)
        if final:
            self.text, self.sent, self.item = "", 0, ""
        return True

    def _observe(self, update: Update) -> bool:
        if update.kind == "thinking" and update.op != "finish":
            if self.thinking is not None:
                return True
            key = update.item_id or f"thought-{self.seq + 1}"
            self.thinking = key, time.monotonic()
            update = replace(update, item_id=key)
        elif self.thinking is not None:
            key, started = self.thinking
            self.thinking = None
            elapsed = int((time.monotonic() - started) * 1000)
            if not self._append(
                Update("thinking", key, "finish", "succeeded", {"duration_ms": elapsed})
            ):
                return False
            if update.kind == "thinking":
                return True
        if update.kind == "assistant" and update.op == "append":
            if (
                self.item
                and update.item_id
                and self.item != update.item_id
                and not self._text(final=True)
            ):
                return False
            self.item = update.item_id or self.item or f"message-{self.seq + 1}"
            self.text += str(update.data.get("text", ""))
            if len(self.text) > _BUFFER_LIMIT:
                self._append(Update("gap", data={"reason": "overflow"}))
                return False
            return True
        if update.kind == "assistant" and self.item and update.item_id in ("", self.item):
            update = replace(update, item_id=self.item)
            if update.data.get("text"):
                # Preserve the streamed text when a large completion cannot fit one line.
                if len(self._encode(update)) > LINE_LIMIT:
                    return self._text(final=True) and self._append(
                        Update("gap", data={"reason": "truncated"})
                    )
                self.text, self.sent, self.item = "", 0, ""
        return self._text(final=True) and self._append(update)

    def flush(self, root: Path, batch: list[Update], secrets: tuple[str, ...]) -> bool:
        self.secrets = secrets
        if self.file is None:
            self.file = open_timeline(root, self.task)
        complete = all(self._observe(update) for update in batch) and self._text(final=False)
        self.file.flush()
        return complete


class Writer:
    def __init__(self, root: Path, task: Task) -> None:
        self.root = root
        self.task = task
        self._pending: list[Update] = []
        self._bytes = 0
        self._ready = asyncio.Event()
        self._closing = False
        self._secrets: tuple[str, ...] = ()
        self._phase: tuple[str, int] | None = None
        self._job = asyncio.create_task(self._run())
        self.phase("executing")

    def phase(self, name: str, pending: int = 0) -> None:
        if self._phase != (name, pending):
            self._phase = name, pending
            state = "waiting" if name.startswith("waiting_") else "running"
            self.emit(Update("phase", state=state, data={"phase": name, "pending_asks": pending}))

    def emit(self, update: Update, secrets: tuple[str, ...] = ()) -> None:
        if self._closing or self._job.done():
            return
        if secrets:
            self._secrets = secrets
        size = sum(
            len(v.encode(errors="replace")) if isinstance(v, str) else 8
            for v in update.data.values()
        )
        previous = self._pending[-1] if self._pending else None
        # Coalesce before applying the item bound. A fast stdout read can contain thousands
        # of tiny deltas without yielding to the flushing task even once.
        if (
            previous is not None
            and update.kind == previous.kind == "assistant"
            and update.op == previous.op == "append"
            and update.item_id == previous.item_id
            and isinstance(old := previous.data.get("text"), str)
            and isinstance(text := update.data.get("text"), str)
            and len(old) + len(text) <= 1024
            and self._bytes + size <= _BUFFER_LIMIT
        ):
            self._pending[-1] = replace(previous, data={"text": old + text})
            self._bytes += size
            if self._bytes >= _FLUSH:
                self._ready.set()
            return
        size += len(update.item_id)
        if len(self._pending) >= 1024 or self._bytes + size > _BUFFER_LIMIT:
            self._closing = True
            self._pending.append(Update("gap", data={"reason": "overflow"}))
        else:
            self._bytes += size
            self._pending.append(update)
        if self._closing or self._bytes >= _FLUSH or update.op != "append":
            self._ready.set()

    async def _run(self) -> None:
        stream = _Stream(self.task)
        try:
            while True:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._ready.wait(), _INTERVAL)
                self._ready.clear()
                batch, self._pending = self._pending, []
                self._bytes = 0
                closing = self._closing
                if batch and not await to_thread_uninterrupted(
                    stream.flush, self.root, batch, self._secrets
                ):
                    break
                if closing:
                    break
        except Exception:
            # Never propagate provider data or filesystem errors to the result collector.
            logging.getLogger(__name__).warning("Incomplete task timeline: %s", self.task.task_id)
        finally:
            self._pending.clear()
            self._secrets = ()
            if stream.file is not None:
                try:
                    await to_thread_uninterrupted(stream.file.close)
                except OSError:
                    logging.getLogger(__name__).warning("Could not close task timeline")

    async def close(self) -> None:
        if not self._closing:
            self.emit(Update("phase", op="finish", data={"phase": "finished"}))
            self._closing = True
            self._ready.set()
        try:
            await asyncio.shield(self._job)
        except asyncio.CancelledError:
            await wait_uninterrupted(self._job)
            raise

    def done(self) -> bool:
        return self._job.done()


class Timelines:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._writers: dict[str, Writer] = {}

    def bind(self, handle: str, task: Task) -> Writer:
        writer = Writer(self.root, task)
        self._writers[handle] = writer
        return writer

    def phase(self, handle: str, phase: str, pending: int = 0) -> None:
        if writer := self._writers.get(handle):
            writer.phase(phase, pending)

    def restart_safe(self) -> bool:
        return all(writer.done() for writer in self._writers.values())

    def owns(self, conversation_id: str) -> bool:
        return any(
            writer.task.conversation_id == conversation_id and not writer.done()
            for writer in self._writers.values()
        )

    async def drain(self, handle: str) -> None:
        if writer := self._writers.get(handle):
            await writer.close()
            if self._writers.get(handle) is writer:
                del self._writers[handle]

    async def close(self) -> None:
        await asyncio.gather(*(self.drain(key) for key in tuple(self._writers)))
