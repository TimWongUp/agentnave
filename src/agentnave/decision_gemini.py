"""Gemini Decisions: the default decision source, and its Files API uploads (ADR-0087,
ADR-0149)."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, cast

from agentnave.decision_http import (
    TIMEOUT_SECONDS,
    build_keyed_request,
    keyed_question,
    parse_json,
    parse_keyed_response,
    post_json,
    send,
)
from agentnave.decision_model import Answers, DecisionError, DecisionRequest, FileInput, ImageInput
from agentnave.decision_sources import GEMINI_MODEL

API_BASE = "https://generativelanguage.googleapis.com"
ENDPOINT = f"{API_BASE}/v1beta/decisions"

# Files API resumable upload (ai.google.dev/gemini-api/docs/files): 8 MiB chunks, a multiple of
# the protocol's 256 KiB granularity, as Google's own SDK sends them.
UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024
UPLOAD_TIMEOUT_SECONDS = 120.0
POLL_INTERVAL_SECONDS = 2.0
PROCESSING_TIMEOUT_SECONDS = 600.0
# Decisions API input block types for uploaded media.
_PART_TYPES = {"audio": "audio", "video": "video", "pdf": "document"}
_FILE_NAME = re.compile(r"files/[A-Za-z0-9_-]{1,128}")
_LOG = logging.getLogger(__name__)


def build_request(request: DecisionRequest, *, model: str = GEMINI_MODEL) -> dict[str, Any]:
    """input, and questions by key: noul, choice (criteria by option) or score (criteria list)."""
    if isinstance(request.input, FileInput):
        return {
            "model": model,
            "input": [
                {
                    "type": _PART_TYPES[request.input.kind],
                    "uri": request.input.uri,
                    "mime_type": request.input.mime_type,
                }
            ],
            "questions": {key: keyed_question(one) for key, one in request.questions.items()},
        }
    if isinstance(request.input, ImageInput):
        parts: list[dict[str, Any]] = []
        if request.input.text:
            parts.append({"type": "text", "text": request.input.text})
        parts.append(
            {
                "type": "image",
                "data": base64.b64encode(request.input.data).decode("ascii"),
                "mime_type": request.input.mime_type,
            }
        )
        return {
            "model": model,
            "input": parts,
            "questions": {key: keyed_question(one) for key, one in request.questions.items()},
        }
    return build_keyed_request(model, request, text_key="input")


def parse_response(body: object, request: DecisionRequest) -> Answers:
    """answers.<key> for each question; a missing or unusable one fails only itself."""
    return parse_keyed_response(body, request)


class GeminiDecisionClient:
    """One POST per request: stdlib only, no redirects, one retry after a network failure."""

    def __init__(
        self,
        api_key: str,
        endpoint: str = ENDPOINT,
        timeout: float = TIMEOUT_SECONDS,
        *,
        model: str = GEMINI_MODEL,
    ) -> None:
        self._key = api_key
        self._model = model
        self._endpoint = endpoint
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"content-type": "application/json", "x-goog-api-key": self._key}

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        body = post_json(
            self._endpoint,
            build_request(request, model=self._model),
            self._headers(),
            timeout=self._timeout if timeout is None else timeout,
            api_key=self._key,
            auth_on_400_api_key=True,
        )
        return parse_response(body, request)


class UploadCancelled(Exception):
    """The scoring task was cancelled while a file was uploading or processing."""


@dataclass(frozen=True)
class UploadedFile:
    """A Files API resource: name (files/...) for get/delete, uri for the decision request."""

    name: str
    uri: str
    mime_type: str
    state: str
    error: str | None = None


def _parse_file(document: object) -> UploadedFile:
    fields = cast(dict[str, Any], document) if isinstance(document, dict) else {}
    name, uri, state = fields.get("name"), fields.get("uri"), fields.get("state")
    mime_type = fields.get("mimeType", "")
    if (
        not isinstance(name, str)
        or not _FILE_NAME.fullmatch(name)
        or not isinstance(uri, str)
        or not uri
        or not isinstance(state, str)
        or not isinstance(mime_type, str)
    ):
        raise DecisionError("bad_response", "The Files API reply has no usable file.")
    error = fields.get("error")
    message = cast(dict[str, Any], error).get("message") if isinstance(error, dict) else None
    return UploadedFile(name, uri, mime_type, state, message if isinstance(message, str) else None)


def _read_chunk(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    remaining = limit
    while remaining > 0:
        chunk = os.read(fd, remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class GeminiFiles:
    """Files API upload, processing poll and delete: stdlib only, no redirects, no retry.

    The upload URL comes from the server, so it must share the API base's scheme, host and port.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = API_BASE,
        *,
        chunk_bytes: int = UPLOAD_CHUNK_BYTES,
        timeout: float = UPLOAD_TIMEOUT_SECONDS,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        processing_timeout: float = PROCESSING_TIMEOUT_SECONDS,
    ) -> None:
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._chunk_bytes = chunk_bytes
        self._timeout = timeout
        self._poll_interval = poll_interval
        self._processing_timeout = processing_timeout

    def _send(
        self, method: str, url: str, data: bytes | None, headers: dict[str, str]
    ) -> tuple[bytes, dict[str, str]]:
        return send(
            method,
            url,
            data,
            {**headers, "x-goog-api-key": self._key},
            timeout=self._timeout,
            api_key=self._key,
            auth_on_400_api_key=True,
        )

    def _check_upload_url(self, url: str | None) -> str:
        base = urllib.parse.urlsplit(self._base)
        try:
            found = urllib.parse.urlsplit(url or "")
            same_origin = (
                found.scheme == base.scheme
                and found.hostname is not None
                and found.hostname == base.hostname
                and found.port == base.port
                and "@" not in found.netloc
            )
        except ValueError:
            same_origin = False
        if not url or not same_origin:
            raise DecisionError(
                "bad_response", "The Files API returned an upload URL on another host."
            )
        return url

    def upload(
        self, fd: int, size: int, mime_type: str, *, cancel: threading.Event
    ) -> UploadedFile:
        """Stream size bytes from fd in chunks through a resumable upload and finalize it."""
        _body, headers = self._send(
            "POST",
            f"{self._base}/upload/v1beta/files",
            json.dumps({"file": {"display_name": "agentnave-score"}}).encode(),
            {
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Header-Content-Length": str(size),
                "X-Goog-Upload-Header-Content-Type": mime_type,
                "Content-Type": "application/json",
            },
        )
        upload_url = self._check_upload_url(headers.get("x-goog-upload-url"))
        offset = 0
        while True:
            if cancel.is_set():
                raise UploadCancelled
            want = min(self._chunk_bytes, size - offset)
            chunk = _read_chunk(fd, want)
            if len(chunk) < want:
                # A short read means the file shrank: never send a truncated chunk.
                raise DecisionError("rejected", "The file changed size while uploading.")
            last = offset + len(chunk) >= size
            body, headers = self._send(
                "POST",
                upload_url,
                chunk,
                {
                    "X-Goog-Upload-Command": "upload, finalize" if last else "upload",
                    "X-Goog-Upload-Offset": str(offset),
                },
            )
            offset += len(chunk)
            status = headers.get("x-goog-upload-status")
            if last:
                return self._finalized(body, status)
            if status != "active":
                raise DecisionError("bad_response", "The Files API stopped the upload.")

    def _finalized(self, body: bytes, status: str | None) -> UploadedFile:
        """The finalized file; on a bad reply, delete any file it names before raising.

        A reply that names no file leaves nothing to delete here; the Files API expires it."""
        try:
            document = parse_json(body)
        except DecisionError:
            document = None
        fields = cast(dict[str, object], document) if isinstance(document, dict) else {}
        found = fields.get("file")
        file_fields = cast(dict[str, object], found) if isinstance(found, dict) else {}
        name = file_fields.get("name")
        try:
            if status != "final":
                raise DecisionError("bad_response", "The Files API did not finalize the upload.")
            return _parse_file(file_fields)
        except DecisionError:
            if isinstance(name, str) and _FILE_NAME.fullmatch(name):
                self.delete(name)
            raise

    def wait_active(self, file: UploadedFile, *, cancel: threading.Event) -> UploadedFile:
        """Poll files.get until ACTIVE; FAILED or the processing timeout raises DecisionError."""
        deadline = time.monotonic() + self._processing_timeout
        while True:
            if file.state == "ACTIVE":
                return file
            if file.state == "FAILED":
                detail = f": {file.error}" if file.error else ""
                raise DecisionError("rejected", f"Gemini could not process the file{detail}")
            if time.monotonic() >= deadline:
                raise DecisionError(
                    "network",
                    f"Gemini did not finish processing the file within "
                    f"{self._processing_timeout:.0f} seconds.",
                )
            if cancel.wait(self._poll_interval):
                raise UploadCancelled
            body, _headers = self._send("GET", f"{self._base}/v1beta/{file.name}", None, {})
            file = _parse_file(parse_json(body))

    def delete(self, name: str) -> None:
        """Delete an uploaded file; a failure is only logged (the Files API expires it in 48 h)."""
        try:
            self._send("DELETE", f"{self._base}/v1beta/{name}", None, {})
        except DecisionError as exc:
            _LOG.warning("Could not delete uploaded Gemini file %s: %s", name, exc.message)
