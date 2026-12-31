"""Generic UTF-8 JSON-RPC 2.0 stdio transport for ACP CLIs.

Stdio framing and request routing adapted from T3 Code (MIT, LICENSE-t3code.txt).
"""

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
type Source = Literal["agent", "agy", "stdin"]
type Frame = tuple[Source, Message | Exception | None]
type AuthErrorDetector = Callable[[bytes], str | None]


def obj(value: object) -> Message:
    return cast(Message, value) if isinstance(value, dict) else {}


def objects(value: object) -> list[Message]:
    return [obj(item) for item in cast(list[object], value)] if isinstance(value, list) else []


class AuthenticationError(RuntimeError):
    pass


class RpcError(RuntimeError):
    def __init__(self, method: str, error: Message) -> None:
        self.code = error.get("code")
        message = str(error.get("message") or f"{method} failed")
        detail = error.get("data")
        self.detail = mask_secrets(f"{message} {detail}" if detail else message)[:16000]
        super().__init__(f"{method} ({self.code}): {self.detail}")


def _read(
    stream: IO[bytes],
    source: Source,
    inbox: queue.Queue[Frame],
    *,
    label: str = "ACP",
    auth_error_detector: AuthErrorDetector | None = None,
    emit_eof: bool = True,
    on_eof: Callable[[], None] | None = None,
) -> None:
    try:
        while line := stream.readline(LINE_LIMIT + 1):
            if len(line) > LINE_LIMIT:
                raise ValueError(f"{label} line exceeded 64 MiB")
            try:
                message = obj(json.loads(line))
            except (UnicodeError, ValueError):
                if source != "stdin" and auth_error_detector is not None:
                    auth_message = auth_error_detector(line)
                    if auth_message:
                        raise AuthenticationError(auth_message) from None
                continue  # CLIs can print startup logs alongside protocol frames
            if message:
                inbox.put((source, message))
    except (OSError, ValueError, RuntimeError) as exc:
        inbox.put((source, exc))
    finally:
        if on_eof is not None:
            on_eof()
        if emit_eof:
            inbox.put((source, None))


class Connection:
    label: str = "ACP"
    agent_source: Source = "agent"

    def __init__(
        self,
        command: list[str],
        cwd: str,
        *,
        label: str = "ACP",
        agent_source: Source = "agent",
        auth_error_detector: AuthErrorDetector | None = None,
        read_stdin: bool = True,
        ignore_stdin_eof: bool = False,
    ) -> None:
        self.label = label
        self.agent_source = agent_source
        argv, executable = popen_args(command)
        self.process = subprocess.Popen(
            argv, executable=executable, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        assert self.process.stdout is not None and self.process.stdin is not None
        self.inbox: queue.Queue[Frame] = queue.Queue()
        self._outbox: queue.Queue[bytes | threading.Event | None] = queue.Queue()
        self._closing = threading.Event()
        self._stdin_closed = threading.Event()
        self._write_error: RuntimeError | None = None
        self.counter = 0
        self._writer = threading.Thread(target=self._write, args=(self.process.stdin,), daemon=True)
        self._writer.start()
        readers: list[tuple[IO[bytes], Source, bool, Callable[[], None] | None]] = [
            (self.process.stdout, agent_source, True, None),
        ]
        if read_stdin:
            readers.append(
                (
                    sys.stdin.buffer,
                    cast(Source, "stdin"),
                    not ignore_stdin_eof,
                    self._stdin_closed.set,
                )
            )
        for stream, source, emit_eof, on_eof in readers:
            threading.Thread(
                target=_read,
                args=(stream, source, self.inbox),
                kwargs={
                    "label": label,
                    "auth_error_detector": auth_error_detector,
                    "emit_eof": emit_eof,
                    "on_eof": on_eof,
                },
                daemon=True,
            ).start()

    @property
    def stdin_eof(self) -> bool:
        closed = getattr(self, "_stdin_closed", None)
        return bool(closed is not None and closed.is_set())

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
                err = RuntimeError(f"{self.label} stdin failed: {exc}")
                self._write_error = err
                self.inbox.put((self.agent_source, err))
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
                    f"{self.label} exited before completing the connection"
                ) from None
            return None
        if isinstance(frame, Exception):
            raise frame
        if frame is None and source != "stdin":
            raise RuntimeError(f"{self.label} closed before replying")
        return source, frame

    def drain_agent(self, incoming: Callable[[Message], None]) -> None:
        """Drain queued agent frames without losing any buffered stdin turns/answers."""
        deferred: list[Frame] = []
        while True:
            try:
                source, frame = self.inbox.get_nowait()
            except queue.Empty:
                break
            if isinstance(frame, Exception):
                raise frame
            if source != "stdin":
                if frame is None:
                    raise RuntimeError(f"{self.label} closed before replying")
                incoming(frame)
            else:
                deferred.append((source, frame))
        for item in deferred:
            self.inbox.put(item)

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
        allow_null: bool = False,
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
                    return response(method, message, allow_null=allow_null)
                incoming(message)
            raise RuntimeError(f"{self.label} input closed")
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


def response(method: str, message: Message, *, allow_null: bool = False) -> Message:
    if "error" in message:
        raise RpcError(method, obj(message["error"]))
    if allow_null and message.get("result") is None:
        return {}
    if not isinstance(message.get("result"), dict):
        raise ValueError(f"{method} returned an invalid result")
    return obj(message["result"])
