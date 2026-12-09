"""A loopback stand-in for the Gemini Files API and Decisions API; nothing leaves the machine."""

from __future__ import annotations

import json
import threading
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

KEY = "AIza-files-secret"
type Recorded = tuple[str, str, dict[str, str], bytes]


def yes_answers(document: Any) -> tuple[int, Any]:
    """Answer every yes/no question with a confident yes."""
    questions: dict[str, Any] = document.get("questions", {})
    return 200, {
        "answers": {key: {"type": "noul", "noul": 0.9, "confidence": 0.9} for key in questions}
    }


class FakeGeminiFiles:
    """Records (method, path, headers, body); file states advance one per files.get."""

    def __init__(self) -> None:
        self.requests: list[Recorded] = []
        # x-goog-upload-url override (for the other-host refusal); None serves this server's own.
        self.upload_url: str | None = None
        # The state finalize returns, then one per files.get (the last one repeats).
        self.states: list[str] = ["PROCESSING", "ACTIVE"]
        self.error_message: str | None = None
        self.decision: Callable[[Any], tuple[int, Any]] = yes_answers
        # When set, the upload start waits for it (to cancel while uploading).
        self.start_gate: threading.Event | None = None
        self.started = threading.Event()
        # x-goog-upload-status on the finalize reply (anything but "final" is a broken finalize).
        self.finalize_status = "final"
        # When set, files.delete waits for it (to observe the time before a delete completes).
        self.delete_gate: threading.Event | None = None
        self._lock = threading.Lock()
        self._files = 0
        self._polls: dict[str, int] = {}
        self._mimes: dict[str, str] = {}
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(length) if length else b""
                headers = {key.lower(): value for key, value in self.headers.items()}
                with owner._lock:
                    owner.requests.append((self.command, self.path, headers, body))
                status, extra, payload = owner._reply(self.command, self.path, headers, body)
                self.send_response(status)
                for key, value in extra.items():
                    self.send_header(key, value)
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_POST = _handle
            do_GET = _handle
            do_DELETE = _handle

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _file(self, name: str, state: str) -> dict[str, Any]:
        document: dict[str, Any] = {
            "name": name,
            "uri": f"{self.base}/v1beta/{name}",
            "mimeType": self._mimes.get(name, ""),
            "state": state,
        }
        if state == "FAILED" and self.error_message:
            document["error"] = {"code": 400, "message": self.error_message}
        return document

    def _reply(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        parsed = urllib.parse.urlsplit(path)
        if method == "POST" and parsed.path == "/upload/v1beta/files" and not parsed.query:
            self.started.set()
            if self.start_gate is not None:
                self.start_gate.wait(5)
            with self._lock:
                self._files += 1
                upload_id = f"u{self._files}"
                self._mimes[f"files/f{self._files}"] = headers.get(
                    "x-goog-upload-header-content-type", ""
                )
            url = self.upload_url or f"{self.base}/upload/v1beta/files?upload_id={upload_id}"
            return 200, {"x-goog-upload-url": url}, b""
        if method == "POST" and parsed.path == "/upload/v1beta/files":
            upload_id = urllib.parse.parse_qs(parsed.query)["upload_id"][0]
            if "finalize" in headers.get("x-goog-upload-command", ""):
                name = f"files/f{upload_id[1:]}"
                document = {"file": self._file(name, self.states[0])}
                status = {"x-goog-upload-status": self.finalize_status}
                return 200, status, json.dumps(document).encode()
            return 200, {"x-goog-upload-status": "active"}, b""
        if method == "GET" and parsed.path.startswith("/v1beta/files/"):
            name = parsed.path.removeprefix("/v1beta/")
            with self._lock:
                self._polls[name] = self._polls.get(name, 0) + 1
                index = min(self._polls[name], len(self.states) - 1)
            return 200, {}, json.dumps(self._file(name, self.states[index])).encode()
        if method == "DELETE" and parsed.path.startswith("/v1beta/files/"):
            if self.delete_gate is not None:
                self.delete_gate.wait(5)
            return 200, {}, b"{}"
        if method == "POST" and parsed.path == "/v1beta/decisions":
            status, document = self.decision(json.loads(body))
            return status, {"content-type": "application/json"}, json.dumps(document).encode()
        return 404, {}, b"{}"

    def calls(self, method: str, prefix: str = "") -> list[Recorded]:
        with self._lock:
            return [one for one in self.requests if one[0] == method and one[1].startswith(prefix)]

    def deleted(self) -> list[str]:
        return [path.removeprefix("/v1beta/") for _m, path, _h, _b in self.calls("DELETE")]

    def decision_bodies(self) -> list[Any]:
        return [json.loads(body) for *_rest, body in self.calls("POST", "/v1beta/decisions")]
