"""UTF-8 JSON-RPC stdio for agy, inside the existing Provider supervisor."""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from typing import IO, Any, Literal, cast

from agentnave.native_prompts import mask_secrets
from agentnave.windows_supervisor import popen_args

LINE_LIMIT = 64 * 1024 * 1024
type Message = dict[str, Any]
type Source = Literal["agy", "stdin"]
type Frame = tuple[Source, Message | Exception | None]


def obj(value: object) -> Message:
    return cast(Message, value) if isinstance(value, dict) else {}


def objects(value: object) -> list[Message]:
    return [obj(item) for item in cast(list[object], value)] if isinstance(value, list) else []


def _read(stream: IO[bytes], source: Source, inbox: queue.Queue[Frame]) -> None:
    try:
        while line := stream.readline(LINE_LIMIT + 1):
            if len(line) > LINE_LIMIT:
                raise ValueError("Antigravity ACP line exceeded 64 MiB")
            try:
                message = obj(json.loads(line))
            except (UnicodeError, ValueError):
                if source == "agy" and b"open the following link to authenticate" in line.lower():
                    raise AuthenticationError("Antigravity login required in the agy CLI") from None
                continue  # agy can print startup logs alongside protocol frames
            if message:
                inbox.put((source, message))
    except (OSError, ValueError, RuntimeError) as exc:
        inbox.put((source, exc))
    finally:
        inbox.put((source, None))


class AuthenticationError(RuntimeError):
    pass


class RpcError(RuntimeError):
    def __init__(self, method: str, error: Message) -> None:
        self.code = error.get("code")
        message = str(error.get("message") or f"{method} failed")
        detail = error.get("data")
        self.detail = mask_secrets(f"{message} {detail}" if detail else message)[:16000]
        super().__init__(f"{method} ({self.code}): {self.detail}")


class Connection:
    def __init__(self, command: list[str], cwd: str) -> None:
        argv, executable = popen_args(command)
        self.process = subprocess.Popen(
            argv, executable=executable, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        assert self.process.stdout is not None and self.process.stdin is not None
        self.inbox: queue.Queue[Frame] = queue.Queue()
        self._outbox: queue.Queue[bytes | threading.Event | None] = queue.Queue()
        self._closing = threading.Event()
        self._write_error: RuntimeError | None = None
        self.counter = 0
        self._writer = threading.Thread(target=self._write, args=(self.process.stdin,), daemon=True)
        self._writer.start()
        for stream, source in ((self.process.stdout, "agy"), (sys.stdin.buffer, "stdin")):
            threading.Thread(target=_read, args=(stream, source, self.inbox), daemon=True).start()

    def _write(self, stream: IO[bytes]) -> None:
        try:
            while (payload := self._outbox.get()) is not None:
                if isinstance(payload, threading.Event):
                    payload.set()
                    continue
                stream.write(payload)
                stream.flush()
        except OSError as exc:
            if not self._closing.is_set():
                err = RuntimeError(f"Antigravity ACP stdin failed: {exc}")
                self._write_error = err
                self.inbox.put(("agy", err))
        finally:
            while True:
                try:
                    pending = self._outbox.get_nowait()
                except queue.Empty:
                    break
                if isinstance(pending, threading.Event):
                    pending.set()
            with suppress(OSError):
                stream.close()

    def flush_writes(self, timeout: float = 2.0) -> bool:
        if self._closing.is_set() or self._write_error is not None or not self._writer.is_alive():
            return False
        done = threading.Event()
        self._outbox.put(done)
        deadline = time.monotonic() + timeout
        while not done.wait(0.05):
            if (
                not self._writer.is_alive()
                or self._write_error is not None
                or self._closing.is_set()
            ):
                return False
            if time.monotonic() >= deadline:
                return False
        return self._write_error is None and not self._closing.is_set()

    def frame(self, timeout: float = 0.2) -> tuple[Source, Message | None] | None:
        try:
            source, frame = self.inbox.get(timeout=timeout)
        except queue.Empty:
            if self._write_error is not None:
                raise self._write_error from None
            if self.process.poll() is not None:
                raise RuntimeError(
                    "Antigravity ACP exited before completing the connection"
                ) from None
            return None
        if isinstance(frame, Exception):
            raise frame
        if frame is None and source == "agy":
            raise RuntimeError("Antigravity ACP closed before replying")
        return source, frame

    def drain_agy(self, incoming: Callable[[Message], None]) -> list[Message | None]:
        """Drain queued agy frames without losing any buffered stdin turns/answers."""
        deferred: list[Frame] = []
        stdin_frames: list[Message | None] = []
        while True:
            try:
                source, frame = self.inbox.get_nowait()
            except queue.Empty:
                break
            if isinstance(frame, Exception):
                raise frame
            if source == "agy":
                if frame is None:
                    raise RuntimeError("Antigravity ACP closed before replying")
                incoming(frame)
            else:
                deferred.append((source, frame))
                stdin_frames.append(frame)
        for item in deferred:
            self.inbox.put(item)
        return stdin_frames

    def send(self, **message: Any) -> None:
        if self._closing.is_set():
            return
        if self._write_error is not None:
            raise self._write_error
        payload = (json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False) + "\n").encode()
        self._outbox.put(payload)

    def request(self, method: str, params: Message) -> int:
        self.counter += 1
        self.send(id=self.counter, method=method, params=params)
        return self.counter

    def call(
        self,
        method: str,
        params: Message,
        incoming: Callable[[Message], None],
        *,
        on_stdin: Callable[[Message], bool] | None = None,
    ) -> Message:
        request_id = self.request(method, params)
        deferred: list[Frame] = []
        try:
            while (frame := self.frame()) is None or frame[1] is not None:
                if frame is None:
                    continue
                if frame[0] == "stdin":
                    assert frame[1] is not None
                    if on_stdin is None or not on_stdin(frame[1]):
                        deferred.append(frame)
                    continue
                message = frame[1]
                assert message is not None
                if "method" not in message and message.get("id") == request_id:
                    return response(method, message)
                incoming(message)
            raise RuntimeError("Antigravity ACP input closed")
        finally:
            for item in deferred:
                self.inbox.put(item)

    def reject(self, message: Message) -> None:
        if "method" in message and "id" in message:
            self.send(id=message["id"], error={"code": -32601, "message": "Method not found"})

    def close(self) -> None:
        if not self._closing.is_set():
            self._closing.set()
            self._outbox.put(None)
            self._writer.join(timeout=1)
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


def response(method: str, message: Message) -> Message:
    if "error" in message:
        raise RpcError(method, obj(message["error"]))
    if not isinstance(message.get("result"), dict):
        raise ValueError(f"{method} returned an invalid result")
    return obj(message["result"])
