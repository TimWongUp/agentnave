"""In-memory scoring job runner, streaming JSONL writer, and delta-only progress files (ADR-0149).

Only actively running jobs live in process memory and block restart_safe(); once a job ends
(finished, cancelled, interrupted, or error), its final status is written to disk, large in-memory
inputs are released, and wait/status queries read directly from the on-disk status + JSONL files.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import functools
import heapq
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from agentnave.decision_engine import DecisionModelConfig
from agentnave.decision_gemini import GeminiFiles, UploadCancelled
from agentnave.decision_model import (
    Answers,
    DecisionClient,
    DecisionError,
    DecisionRequest,
    FileInput,
    Question,
)
from agentnave.decision_sources import CAPABILITIES, MediaModality
from agentnave.mcp_payloads import ScoreCountsPayload, ScoreTaskPayload, ScoreTopItemPayload
from agentnave.score_paths import (
    CheckedFile,
    LocalFileKind,
    ScorePathError,
    open_checked_file,
    read_checked_image,
)
from agentnave.score_rules import (
    ScoreRuleInput,
    Verdict,
    evaluate_item,
    serialize_answers,
)
from agentnave.store import write_file

SCORES_DIR = "scores"
PROGRESS_INTERVAL_SECONDS = 1.0
_TOP_TEXT_PREVIEW_CHARS = 160
_SCORE_ID_RE = re.compile(r"^score-[0-9a-f]{12}$")
_STATUS_NAME_RE = re.compile(r"^score-[0-9a-f]{12}\.json$")
MAX_CHECKS_FILE_BYTES = 256 * 1024
_LOG = logging.getLogger(__name__)
# Audio, video and PDF items upload, wait for processing (up to minutes) and score on their own
# small pool shared by every task, so they never tie up asyncio's default executor.
MEDIA_WORKERS = 4
_MEDIA_EXECUTOR = ThreadPoolExecutor(max_workers=MEDIA_WORKERS, thread_name_prefix="score-media")


def is_score_status_file(path: Path) -> bool:
    return bool(_STATUS_NAME_RE.fullmatch(path.name)) and not path.is_symlink() and path.is_file()


type ScoreJobStatus = Literal["running", "finished", "cancelled", "interrupted", "error"]
type _TerminalStatus = Literal["finished", "cancelled", "interrupted", "error"]
type _ProgressKey = tuple[ScoreJobStatus, int, int, int, int, int, str | None]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _compact_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _preview_text(text: str) -> str:
    if len(text) <= _TOP_TEXT_PREVIEW_CHARS:
        return text
    return text[: _TOP_TEXT_PREVIEW_CHARS - 1] + "…"


def _preview_object(raw_object: Mapping[str, Any]) -> dict[str, str]:
    """Rebuilt from kind and path or text only, so a video row's `file` never reaches a reply."""
    kind = str(raw_object.get("kind", "text"))
    if kind in ("image", "audio", "video", "pdf"):
        return {"kind": kind, "path": str(raw_object.get("path", ""))}
    return {"kind": "text", "text": _preview_text(str(raw_object.get("text", "")))}


def is_pid_alive(pid: int) -> bool:
    """Return True if process `pid` appears to be running on this machine."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return False
        kernel32 = windll.kernel32
        open_process = kernel32.OpenProcess
        open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        open_process.restype = ctypes.c_void_p
        get_exit = kernel32.GetExitCodeProcess
        get_exit.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        get_exit.restype = ctypes.c_int
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int

        access = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
        handle = open_process(access, 0, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_uint32(0)
            if not get_exit(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            close_handle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class UploadTracker:
    """Thread-safe count of media items between upload start and the end of their delete.

    While it is above zero a remote Files API file may still exist, so restart_safe() is False
    even after the owning job has ended."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    @contextlib.contextmanager
    def track(self) -> Generator[None]:
        with self._lock:
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active


@dataclass(frozen=True)
class PreparedScoreItem:
    """One validated item ready to be scored."""

    index: int
    id: str
    kind: Literal["text"] | LocalFileKind
    text: str | None = None
    file: CheckedFile | None = None

    def object_field(
        self, *, preview: bool = False, file: Mapping[str, str | int] | None = None
    ) -> dict[str, Any]:
        if self.kind == "text":
            assert self.text is not None
            return {"kind": "text", "text": _preview_text(self.text) if preview else self.text}
        assert self.file is not None
        # `path` stays the caller's string. Only a video row also records the identity of the
        # file it uploaded, for the tray's player (ADR-0149 §4, §6); replies never echo it.
        field: dict[str, Any] = {"kind": self.kind, "path": self.file.caller_path}
        if self.kind == "video" and file:
            field["file"] = dict(file)
        return field


@dataclass(frozen=True)
class _FinishedScore:
    """Tiny handle kept after a job finishes so wait/cancel reads from disk without holding inputs."""

    score_id: str
    status_path: Path
    results_path: Path
    inbox_key: str | None
    fallback: ScoreTaskPayload


def _top_from_jsonl(results_path: Path, top_n: int) -> list[ScoreTopItemPayload]:
    """Stream results_path line-by-line keeping only the top_n kept items by descending score."""
    if top_n <= 0 or not results_path.is_file():
        return []
    # Maintain a min-heap of size <= top_n keyed by (score, -index) so ties keep earlier items.
    heap: list[tuple[float, int, ScoreTopItemPayload]] = []
    try:
        with results_path.open("r", encoding="utf-8") as handle:
            for index, raw_line in enumerate(handle):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    parsed: object = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(parsed, dict):
                    continue
                row = cast(dict[str, Any], parsed)
                if row.get("verdict") != "keep":
                    continue
                raw_score = row.get("score")
                if not isinstance(raw_score, (int, float)) or isinstance(raw_score, bool):
                    continue
                raw_obj = row.get("object")
                obj = (
                    _preview_object(cast(Mapping[str, Any], raw_obj))
                    if isinstance(raw_obj, dict)
                    else {"kind": "text", "text": ""}
                )
                entry: ScoreTopItemPayload = {
                    "id": str(row.get("id", "")),
                    "score": float(raw_score),
                    "object": obj,
                    "verdict": "keep",
                }
                key = (float(raw_score), -index, entry)
                if len(heap) < top_n:
                    heapq.heappush(heap, key)
                elif key[:2] > heap[0][:2]:
                    heapq.heapreplace(heap, key)
    except OSError:
        return []
    ordered = sorted(heap, key=lambda item: (-item[0], -item[1]))
    return [item[2] for item in ordered]


def _int_field(mapping: Mapping[str, Any], key: str, default: int | None = None) -> int:
    value = mapping.get(key)
    if value is None:
        if default is not None:
            return default
        raise ValueError(f"missing {key}")
    if isinstance(value, bool):
        raise TypeError(f"bool for {key}")
    return int(value)


def _parse_disk_payload(
    score_id: str,
    status_path: Path,
    results_path: Path,
    *,
    fallback: ScoreTaskPayload | None = None,
    pid_alive: Callable[[int], bool] = is_pid_alive,
) -> ScoreTaskPayload | None:
    """Parse a terminal ScoreTaskPayload from status_path + results_path.

    When fallback is given (in-memory finished job), any read/format error returns fallback.
    When fallback is None (post-restart disk lookup), missing, corrupt, or live-running files
    return None so the caller treats the id as unknown.
    """
    try:
        if status_path.is_symlink() or not status_path.is_file():
            return dict(fallback) if fallback is not None else None  # type: ignore[return-value]
        raw: object = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return dict(fallback) if fallback is not None else None  # type: ignore[return-value]
    if not isinstance(raw, dict):
        return dict(fallback) if fallback is not None else None  # type: ignore[return-value]
    doc = cast(dict[str, Any], raw)
    raw_counts = doc.get("counts")
    if not isinstance(raw_counts, dict):
        if fallback is None:
            return None
        counts_map: dict[str, Any] = {}
    else:
        counts_map = cast(dict[str, Any], raw_counts)
    raw_source = doc.get("source")
    if not isinstance(raw_source, dict):
        if fallback is None:
            return None
        source_map: dict[str, Any] = {}
    else:
        source_map = cast(dict[str, Any], raw_source)
    raw_status = doc.get("status")
    if raw_status == "running" and fallback is None:
        pid = doc.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool) and pid_alive(pid):
            return None
        status: ScoreJobStatus = "interrupted"
    elif raw_status in ("running", "finished", "cancelled", "interrupted", "error"):
        status = raw_status
    elif fallback is not None:
        status = fallback["status"]
    else:
        return None
    try:
        provider = source_map.get(
            "provider", fallback["source"].get("provider") if fallback else None
        )
        model = source_map.get("model", fallback["source"].get("model") if fallback else None)
        if not isinstance(provider, str) or not isinstance(model, str):
            raise TypeError("invalid source")
        payload: ScoreTaskPayload = {
            "score_id": str(doc.get("score_id", score_id)),
            "status": status,
            "reason": "finished",
            "source": {"provider": provider, "model": model},
            "total": _int_field(doc, "total", fallback["total"] if fallback else None),
            "completed": _int_field(doc, "completed", fallback["completed"] if fallback else None),
            "counts": {
                "keep": _int_field(counts_map, "keep", 0 if fallback else None),
                "drop": _int_field(counts_map, "drop", 0 if fallback else None),
                "review": _int_field(counts_map, "review", 0 if fallback else None),
            },
            "errors": _int_field(doc, "errors", 0 if fallback else None),
            "results_path": str(results_path),
            "status_path": str(status_path),
        }
    except (TypeError, ValueError, OverflowError):  # a damaged count reads as the fallback
        return dict(fallback) if fallback is not None else None  # type: ignore[return-value]
    elapsed_ms = doc.get("elapsed_ms")
    if isinstance(elapsed_ms, int) and not isinstance(elapsed_ms, bool):
        payload["elapsed_ms"] = elapsed_ms
    error_msg = doc.get("error")
    if isinstance(error_msg, str) and error_msg:
        payload["error"] = error_msg
    top_n = doc.get("top_n")
    if isinstance(top_n, int) and not isinstance(top_n, bool) and top_n > 0:
        payload["top"] = _top_from_jsonl(results_path, top_n)
    return payload


def _payload_from_disk(entry: _FinishedScore) -> ScoreTaskPayload:
    """Reconstruct a finished ScoreTaskPayload from status_path + results_path."""
    found = _parse_disk_payload(
        entry.score_id, entry.status_path, entry.results_path, fallback=entry.fallback
    )
    assert found is not None
    return found


@dataclass
class ScoreJob:
    """One active scoring task and its on-disk JSONL + progress files."""

    score_id: str
    config: DecisionModelConfig
    client: DecisionClient | None
    items: tuple[PreparedScoreItem, ...]
    questions: Mapping[str, Question]
    rules: Mapping[str, ScoreRuleInput]
    results_path: Path
    status_path: Path
    top_n: int | None = None
    rank_by: str | None = None
    title: str | None = None
    inbox_key: str | None = None
    progress_interval: float = PROGRESS_INTERVAL_SECONDS
    on_change: Callable[[], None] | None = None
    on_finish: Callable[[ScoreJob], None] | None = None
    # Files API uploads for audio, video and PDF items (Gemini only); None for other batches.
    uploader: GeminiFiles | None = None
    uploads: UploadTracker = field(default_factory=UploadTracker)

    total: int = 0
    status: ScoreJobStatus = "running"
    completed: int = 0
    keep: int = 0
    drop: int = 0
    review: int = 0
    errors: int = 0
    error_message: str | None = None
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = ""
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_requested: bool = False
    # Set when the job ends: worker threads stop uploading and polling, then delete remote files.
    _cancel_event: threading.Event = field(default_factory=threading.Event)
    _stopped: bool = False
    _write_lock: threading.Lock = field(default_factory=threading.Lock)
    _last_progress_key: _ProgressKey | None = None
    _runner: asyncio.Task[None] | None = None
    _progress_task: asyncio.Task[None] | None = None

    def __post_init__(self) -> None:
        self.total = len(self.items)
        if not self.updated_at:
            self.updated_at = self.created_at

    @property
    def finished(self) -> bool:
        return self.status != "running"

    def source_payload(self) -> dict[str, str]:
        return {"provider": self.config.provider, "model": self.config.model}

    def counts_payload(self) -> ScoreCountsPayload:
        return {"keep": self.keep, "drop": self.drop, "review": self.review}

    def _progress_key(self) -> _ProgressKey:
        return (
            self.status,
            self.completed,
            self.keep,
            self.drop,
            self.review,
            self.errors,
            self.error_message,
        )

    def _elapsed_ms(self) -> int:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return round((end - self.started_at) * 1000)

    def status_document(self, *, updated_at: str | None = None) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "version": 1,
            "score_id": self.score_id,
            "pid": os.getpid(),
            "source": self.source_payload(),
            "status": self.status,
            "total": self.total,
            "completed": self.completed,
            "counts": self.counts_payload(),
            "errors": self.errors,
            "results_path": str(self.results_path),
            "created_at": self.created_at,
            "updated_at": self.updated_at if updated_at is None else updated_at,
        }
        if self.finished:
            doc["elapsed_ms"] = self._elapsed_ms()
        if self.title is not None:
            doc["title"] = self.title
        if self.top_n is not None:
            doc["top_n"] = self.top_n
        if self.rank_by is not None:
            doc["rank_by"] = self.rank_by
        if self.error_message is not None:
            doc["error"] = self.error_message
        return doc

    def flush_progress_if_changed(self, *, force: bool = False) -> bool:
        """Write status_path only when progress or status changed; record key only after write succeeds."""
        with self._write_lock:
            key = self._progress_key()
            if not force and key == self._last_progress_key:
                return False
            next_updated = self.updated_at if self._last_progress_key is None else _now_iso()
            body = _compact_json_bytes(self.status_document(updated_at=next_updated))
        self.status_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_file(self.status_path, body)
        with self._write_lock:
            self.updated_at = next_updated
            self._last_progress_key = key
        return True

    @property
    def checks_path(self) -> Path:
        return self.status_path.with_name(f"{self.score_id}.checks.json")

    def _write_checks(self, checks_doc: Mapping[str, Any]) -> None:
        """Write the check metadata once; skip it past MAX_CHECKS_FILE_BYTES (ADR-0149 §4)."""
        body = _compact_json_bytes(checks_doc)
        if len(body) > MAX_CHECKS_FILE_BYTES:
            _LOG.warning(
                "Skipped check metadata for %s: %d bytes exceeds %d",
                self.score_id,
                len(body),
                MAX_CHECKS_FILE_BYTES,
            )
            return
        try:
            write_file(self.checks_path, body)
        except OSError:
            _LOG.warning("Could not write check metadata for %s", self.score_id, exc_info=True)

    def start(self, checks_doc: Mapping[str, Any] | None = None) -> None:
        self.results_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.results_path.touch(exist_ok=True)
        if checks_doc is not None:
            self._write_checks(checks_doc)
        self.flush_progress_if_changed(force=True)
        loop = asyncio.get_running_loop()
        self._runner = loop.create_task(self._run(), name=f"score-{self.score_id}")
        self._progress_task = loop.create_task(
            self._progress_loop(), name=f"score-progress-{self.score_id}"
        )

    def _stop_progress_task(self) -> None:
        if self._progress_task is not None and not self._progress_task.done():
            self._progress_task.cancel()

    async def _progress_loop(self) -> None:
        try:
            while not self.done.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.done.wait(), self.progress_interval)
                if self.done.is_set():
                    break
                try:
                    self.flush_progress_if_changed()
                except OSError:
                    _LOG.warning(
                        "Could not write score progress for %s", self.score_id, exc_info=True
                    )
        except asyncio.CancelledError:
            return

    def _evaluate(
        self,
        item: PreparedScoreItem,
        client: DecisionClient,
        uploader: GeminiFiles | None,
        questions: Mapping[str, Question],
        identity: dict[str, str | int],
    ) -> Answers:
        caps = CAPABILITIES[self.config.provider]
        kind = item.kind
        if kind == "text":
            assert item.text is not None
            return client.evaluate(DecisionRequest(item.text, questions))
        assert item.file is not None
        if kind == "image":
            assert caps.max_image_bytes is not None
            image = read_checked_image(
                item.file,
                max_bytes=caps.max_image_bytes,
                allowed_mimes=caps.image_mime_types,
                source_name=self.config.provider,
            )
            return client.evaluate(DecisionRequest(image, questions))
        assert uploader is not None
        return self._evaluate_uploaded(kind, item.file, client, uploader, questions, identity)

    def _evaluate_uploaded(
        self,
        kind: MediaModality,
        file: CheckedFile,
        client: DecisionClient,
        uploader: GeminiFiles,
        questions: Mapping[str, Question],
        identity: dict[str, str | int],
    ) -> Answers:
        """Upload from the O_NOFOLLOW fd, wait until ACTIVE, score, and always delete the file.

        Counted in self.uploads from before the upload until the delete returns; a cancelled
        job skips the upload, or the decision request, and goes straight to the delete."""
        with self.uploads.track():
            if self._cancel_event.is_set():
                raise UploadCancelled
            return self._upload_and_evaluate(kind, file, client, uploader, questions, identity)

    def _upload_and_evaluate(
        self,
        kind: MediaModality,
        file: CheckedFile,
        client: DecisionClient,
        uploader: GeminiFiles,
        questions: Mapping[str, Question],
        identity: dict[str, str | int],
    ) -> Answers:
        """Upload, then score; `identity` receives the uploaded fd's identity once sent."""
        limit = CAPABILITIES[self.config.provider].media[kind]
        with open_checked_file(
            file,
            max_bytes=limit.max_bytes,
            allowed_mimes=limit.mime_types,
            source_name=self.config.provider,
        ) as opened:
            mime_type = opened.mime_type
            uploaded = uploader.upload(opened.fd, opened.size, mime_type, cancel=self._cancel_event)
            identity.update(opened.identity())
        try:
            active = uploader.wait_active(uploaded, cancel=self._cancel_event)
            if self._cancel_event.is_set():
                raise UploadCancelled
            return client.evaluate(
                DecisionRequest(FileInput(kind, active.uri, mime_type), questions)
            )
        finally:
            uploader.delete(uploaded.name)

    def _record_line(self, line_doc: dict[str, Any], verdict: Verdict, *, had_error: bool) -> None:
        encoded = json.dumps(line_doc, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            if self._stopped:
                return
            with self.results_path.open("a", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
            self.completed += 1
            if verdict == "keep":
                self.keep += 1
            elif verdict == "drop":
                self.drop += 1
            else:
                self.review += 1
            if had_error:
                self.errors += 1

    def _score_one_sync(
        self,
        item: PreparedScoreItem,
        client: DecisionClient,
        uploader: GeminiFiles | None,
        questions: Mapping[str, Question],
        rules: Mapping[str, ScoreRuleInput],
    ) -> tuple[dict[str, Any], Verdict, bool]:
        identity: dict[str, str | int] = {}
        try:
            answers = self._evaluate(item, client, uploader, questions, identity)
        except (DecisionError, ScorePathError, UploadCancelled, ValueError, OSError) as exc:
            if isinstance(exc, DecisionError):
                reason, code = f"{exc.code}: {exc.message}", exc.code
            elif isinstance(exc, UploadCancelled):
                reason = code = "cancelled"
            else:
                reason, code = str(exc), "file_error"
            line: dict[str, Any] = {
                "id": item.id,
                "object": item.object_field(file=identity),
                "source": self.source_payload(),
                "status": "error",
                "answers": {},
                "verdict": "review",
                "reasons": [reason],
                "why": [{"check": None, "code": code}],
            }
            return line, "review", True

        evaluation = evaluate_item(questions, answers, rules, rank_by=self.rank_by)
        line = {
            "id": item.id,
            "object": item.object_field(file=identity),
            "source": self.source_payload(),
            "status": "scored",
            "answers": serialize_answers(questions, answers),
            "verdict": evaluation.verdict,
            "reasons": list(evaluation.reasons),
            "why": list(evaluation.why),
        }
        if evaluation.score is not None:
            line["score"] = evaluation.score
        return line, evaluation.verdict, evaluation.has_error

    async def _run(self) -> None:
        # Per-task semaphore capped by source capability (Inspect create_sample_semaphore style).
        limit = max(1, CAPABILITIES[self.config.provider].max_concurrency)
        semaphore = asyncio.Semaphore(limit)
        client = self.client
        assert client is not None
        uploader = self.uploader
        questions = self.questions
        rules = self.rules

        async def worker(item: PreparedScoreItem) -> None:
            if self.cancel_requested or self._stopped:
                return
            async with semaphore:
                if self.cancel_requested or self._stopped:
                    return
                call = functools.partial(
                    self._score_one_sync, item, client, uploader, questions, rules
                )
                if item.kind in ("audio", "video", "pdf"):
                    loop = asyncio.get_running_loop()
                    line, verdict, had_error = await loop.run_in_executor(_MEDIA_EXECUTOR, call)
                else:
                    line, verdict, had_error = await asyncio.to_thread(call)
                self._record_line(line, verdict, had_error=had_error)

        tasks = [asyncio.create_task(worker(item)) for item in self.items]
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        except Exception as exc:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            _LOG.exception("Score job %s failed unexpectedly", self.score_id)
            self._finish("error", error=f"{type(exc).__name__}: {exc}")
            self._stop_progress_task()
        else:
            self._finish("cancelled" if self.cancel_requested else "finished")
            self._stop_progress_task()

    def _release_memory(self) -> None:
        self.items = ()
        self.questions = {}
        self.rules = {}
        self.client = None
        self.uploader = None

    def _finish(self, final_status: _TerminalStatus, *, error: str | None = None) -> None:
        with self._write_lock:
            if self._stopped:
                return
            self._stopped = True
            self._cancel_event.set()
            self.status = final_status
            self.error_message = error
            self.finished_at = time.monotonic()
        try:
            self.flush_progress_if_changed()
        except OSError:
            _LOG.warning("Could not write final score status for %s", self.score_id, exc_info=True)
        self._release_memory()
        if self.on_finish is not None:
            self.on_finish(self)
        self.done.set()
        if self.on_change is not None:
            self.on_change()

    async def stop(self, final_status: Literal["cancelled", "interrupted"]) -> None:
        """Stop issuing new requests, preserve written JSONL lines, and mark terminal status."""
        self.cancel_requested = True
        self._cancel_event.set()
        self._finish(final_status)
        if self._runner is not None and not self._runner.done():
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
        if self._progress_task is not None and not self._progress_task.done():
            self._progress_task.cancel()
            await asyncio.gather(self._progress_task, return_exceptions=True)

    def payload(
        self, *, reason: Literal["started", "wait_elapsed", "finished"] | None = None
    ) -> ScoreTaskPayload:
        resolved_reason: Literal["started", "wait_elapsed", "finished"] = (
            "finished" if self.finished else (reason or "wait_elapsed")
        )
        with self._write_lock:
            result: ScoreTaskPayload = {
                "score_id": self.score_id,
                "status": self.status,
                "reason": resolved_reason,
                "source": self.source_payload(),
                "total": self.total,
                "completed": self.completed,
                "counts": self.counts_payload(),
                "errors": self.errors,
                "results_path": str(self.results_path),
                "status_path": str(self.status_path),
                "elapsed_ms": self._elapsed_ms(),
            }
            if self.error_message is not None:
                result["error"] = self.error_message
        if self.finished and self.top_n is not None:
            result["top"] = _top_from_jsonl(self.results_path, self.top_n)
        return result


class ScoreManager:
    """Process-local registry of scoring jobs for this MCP server."""

    def __init__(
        self,
        root: Path,
        *,
        on_change: Callable[[], None] | None = None,
        progress_interval: float = PROGRESS_INTERVAL_SECONDS,
    ) -> None:
        self.root = root
        self.scores_dir = root / SCORES_DIR
        self._on_change = on_change
        self._progress_interval = progress_interval
        self._jobs: dict[str, ScoreJob] = {}
        self._finished: dict[str, _FinishedScore] = {}
        self._delivered: set[str] = set()
        self._uploads = UploadTracker()

    def _on_job_finished(self, job: ScoreJob) -> None:
        fallback = job.payload(reason="finished")
        self._finished[job.score_id] = _FinishedScore(
            score_id=job.score_id,
            status_path=job.status_path,
            results_path=job.results_path,
            inbox_key=job.inbox_key,
            fallback=fallback,
        )
        self._jobs.pop(job.score_id, None)

    def start_job(
        self,
        *,
        config: DecisionModelConfig,
        client: DecisionClient,
        items: Sequence[PreparedScoreItem],
        questions: Mapping[str, Question],
        rules: Mapping[str, ScoreRuleInput],
        top_n: int | None = None,
        rank_by: str | None = None,
        title: str | None = None,
        inbox_key: str | None = None,
        uploader: GeminiFiles | None = None,
        checks_doc: Mapping[str, Any] | None = None,
    ) -> ScoreJob:
        score_id = f"score-{uuid4().hex[:12]}"
        job = ScoreJob(
            score_id=score_id,
            config=config,
            client=client,
            items=tuple(items),
            questions=dict(questions),
            rules=dict(rules),
            results_path=self.scores_dir / f"{score_id}.jsonl",
            status_path=self.scores_dir / f"{score_id}.json",
            top_n=top_n,
            rank_by=rank_by,
            title=title,
            inbox_key=inbox_key,
            progress_interval=self._progress_interval,
            on_change=self._on_change,
            on_finish=self._on_job_finished,
            uploader=uploader,
            uploads=self._uploads,
        )
        self._jobs[score_id] = job
        job.start(checks_doc)
        return job

    def _disk_payload(self, handle: str) -> ScoreTaskPayload | None:
        """Read a terminal score payload from disk by strictly validated score_id (post-restart)."""
        if not _SCORE_ID_RE.fullmatch(handle):
            return None
        return _parse_disk_payload(
            handle,
            self.scores_dir / f"{handle}.json",
            self.scores_dir / f"{handle}.jsonl",
            fallback=None,
        )

    def known(self, handle: str) -> bool:
        return (
            handle in self._jobs
            or handle in self._finished
            or self._disk_payload(handle) is not None
        )

    def is_finished(self, score_id: str) -> bool:
        if score_id in self._finished:
            return True
        if (job := self._jobs.get(score_id)) is not None:
            return job.finished
        return self._disk_payload(score_id) is not None

    def payload(
        self, score_id: str, *, reason: Literal["started", "wait_elapsed", "finished"] | None = None
    ) -> ScoreTaskPayload:
        if (job := self._jobs.get(score_id)) is not None:
            return job.payload(reason=reason)
        if (entry := self._finished.get(score_id)) is not None:
            return _payload_from_disk(entry)
        disk = self._disk_payload(score_id)
        if disk is None:
            raise KeyError(score_id)
        return disk

    def job_status(self, score_id: str) -> str:
        """running, finished, cancelled, interrupted or error."""
        if (job := self._jobs.get(score_id)) is not None:
            return job.status
        if (entry := self._finished.get(score_id)) is not None:
            return entry.fallback["status"]
        return self.payload(score_id)["status"]

    def mark_delivered(self, score_id: str) -> None:
        if self.is_finished(score_id):
            self._delivered.add(score_id)

    def delivered(self, score_id: str) -> bool:
        return score_id in self._delivered

    def inbox(self, inbox_key: str | None) -> list[str]:
        """Undelivered score jobs associated with inbox_key."""
        if inbox_key is None:
            return []
        active = [
            score_id
            for score_id, job in self._jobs.items()
            if job.inbox_key == inbox_key and score_id not in self._delivered
        ]
        ended = [
            score_id
            for score_id, entry in self._finished.items()
            if entry.inbox_key == inbox_key and score_id not in self._delivered
        ]
        return [*active, *ended]

    async def wait(self, score_id: str, timeout_seconds: float) -> bool:
        """Wait up to timeout_seconds for score_id to finish; return True if finished."""
        if score_id in self._finished:
            return True
        if (job := self._jobs.get(score_id)) is not None:
            if job.finished or timeout_seconds <= 0:
                return job.finished
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(job.done.wait(), timeout_seconds)
            return self.is_finished(score_id)
        if self._disk_payload(score_id) is not None:
            return True
        raise KeyError(score_id)

    async def cancel(self, score_id: str) -> ScoreTaskPayload:
        if (job := self._jobs.get(score_id)) is not None and not job.finished:
            await job.stop("cancelled")
        self._delivered.add(score_id)
        return self.payload(score_id, reason="finished")

    def restart_safe(self) -> bool:
        """Running score jobs, and media uploads not yet deleted (even of an ended job), block
        relay hot-swaps; finished results are already on disk."""
        return self._uploads.active == 0 and not any(
            not job.finished for job in self._jobs.values()
        )

    async def shutdown(self) -> None:
        """Mark all still-running score jobs as interrupted on server exit, preserving results."""
        active = [job for job in list(self._jobs.values()) if not job.finished]
        if not active:
            return
        await asyncio.gather(*(job.stop("interrupted") for job in active), return_exceptions=True)

    def recover_interrupted(self, *, pid_alive: Callable[[int], bool] = is_pid_alive) -> list[str]:
        """Mark orphaned running score status files from crashed servers as interrupted."""
        return mark_orphaned_scores_interrupted(self.scores_dir, pid_alive=pid_alive)


def mark_orphaned_scores_interrupted(
    scores_dir: Path, *, pid_alive: Callable[[int], bool] = is_pid_alive
) -> list[str]:
    """Scan scores_dir for status files stuck in 'running' whose owner PID is gone."""
    if not scores_dir.is_dir():
        return []
    recovered: list[str] = []
    for path in sorted(scores_dir.glob("score-*.json")):
        # Only status files; never the write-once `<score_id>.checks.json` metadata.
        if not is_score_status_file(path):
            continue
        try:
            raw: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(raw, dict):
            continue
        doc = cast(dict[str, Any], raw)
        if doc.get("status") != "running":
            continue
        pid = doc.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool) and pid_alive(pid):
            continue
        doc["status"] = "interrupted"
        doc["updated_at"] = _now_iso()
        try:
            write_file(path, _compact_json_bytes(doc))
        except OSError:
            _LOG.warning("Could not mark orphaned score %s interrupted", path.name, exc_info=True)
            continue
        score_id = doc.get("score_id")
        recovered.append(score_id if isinstance(score_id, str) else path.stem)
    return recovered
