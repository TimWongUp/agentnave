"""In-memory scoring job runner, streaming JSONL writer, and delta-only progress files (ADR-0149).

Jobs live in this server process only (no cross-restart resume). Running or undelivered jobs
block restart_safe(); cancelling stops new requests while preserving written JSONL lines;
service shutdown or crash marks incomplete jobs as interrupted while keeping partial results.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from agentnave.decision_engine import DecisionModelConfig
from agentnave.decision_model import (
    DecisionClient,
    DecisionError,
    DecisionInput,
    DecisionRequest,
    Question,
)
from agentnave.decision_sources import CAPABILITIES
from agentnave.mcp_payloads import ScoreCountsPayload, ScoreTaskPayload, ScoreTopItemPayload
from agentnave.score_paths import CheckedImagePath, ScorePathError, read_checked_image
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
_LOG = logging.getLogger(__name__)

type ScoreJobStatus = Literal["running", "finished", "cancelled", "interrupted"]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _compact_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _preview_text(text: str) -> str:
    if len(text) <= _TOP_TEXT_PREVIEW_CHARS:
        return text
    return text[: _TOP_TEXT_PREVIEW_CHARS - 1] + "…"


def is_pid_alive(pid: int) -> bool:
    """Return True if process `pid` appears to be running on this machine."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        kernel32 = getattr(ctypes, "windll", None)
        if kernel32 is None:
            return False
        access = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
        handle = kernel32.kernel32.OpenProcess(access, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if not kernel32.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class PreparedScoreItem:
    """One validated item ready to be scored."""

    index: int
    id: str
    kind: Literal["text", "image"]
    text: str | None = None
    image: CheckedImagePath | None = None

    def object_field(self, *, preview: bool = False) -> dict[str, str]:
        if self.kind == "text":
            assert self.text is not None
            return {"kind": "text", "text": _preview_text(self.text) if preview else self.text}
        assert self.image is not None
        # Never record resolved realpaths or symlink targets; record only caller's path string.
        return {"kind": "image", "path": self.image.caller_path}


@dataclass(frozen=True)
class _RankedEntry:
    index: int
    id: str
    score: float
    obj: dict[str, str]
    verdict: Verdict


type _ProgressKey = tuple[ScoreJobStatus, int, int, int, int, int]


@dataclass
class ScoreJob:
    """One in-memory scoring task and its on-disk JSONL + progress files."""

    score_id: str
    config: DecisionModelConfig
    client: DecisionClient
    items: tuple[PreparedScoreItem, ...]
    questions: Mapping[str, Question]
    rules: Mapping[str, ScoreRuleInput]
    results_path: Path
    status_path: Path
    top_n: int | None = None
    rank_by: str | None = None
    inbox_key: str | None = None
    progress_interval: float = PROGRESS_INTERVAL_SECONDS
    on_change: Callable[[], None] | None = None

    status: ScoreJobStatus = "running"
    completed: int = 0
    keep: int = 0
    drop: int = 0
    review: int = 0
    errors: int = 0
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = ""
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_requested: bool = False
    _stopped: bool = False
    _ranked: list[_RankedEntry] = field(default_factory=list[_RankedEntry])
    _write_lock: threading.Lock = field(default_factory=threading.Lock)
    _last_progress_key: _ProgressKey | None = None
    _runner: asyncio.Task[None] | None = None
    _progress_task: asyncio.Task[None] | None = None

    def __post_init__(self) -> None:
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
        return (self.status, self.completed, self.keep, self.drop, self.review, self.errors)

    def status_document(self) -> dict[str, Any]:
        return {
            "version": 1,
            "score_id": self.score_id,
            "pid": os.getpid(),
            "source": self.source_payload(),
            "status": self.status,
            "total": len(self.items),
            "completed": self.completed,
            "counts": self.counts_payload(),
            "errors": self.errors,
            "results_path": str(self.results_path),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def flush_progress_if_changed(self, *, force: bool = False) -> bool:
        """Write status_path only when progress or status changed (delta-only)."""
        with self._write_lock:
            key = self._progress_key()
            if not force and key == self._last_progress_key:
                return False
            if self._last_progress_key is not None:
                self.updated_at = _now_iso()
            body = _compact_json_bytes(self.status_document())
            self._last_progress_key = key
        self.status_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_file(self.status_path, body)
        return True

    def start(self) -> None:
        self.results_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.results_path.touch(exist_ok=True)
        self.flush_progress_if_changed(force=True)
        loop = asyncio.get_running_loop()
        self._runner = loop.create_task(self._run(), name=f"score-{self.score_id}")
        self._progress_task = loop.create_task(
            self._progress_loop(), name=f"score-progress-{self.score_id}"
        )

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

    def _load_item_input(self, item: PreparedScoreItem) -> DecisionInput:
        if item.kind == "text":
            assert item.text is not None
            return item.text
        assert item.image is not None
        caps = CAPABILITIES[self.config.provider]
        assert caps.max_image_bytes is not None
        return read_checked_image(
            item.image,
            max_bytes=caps.max_image_bytes,
            allowed_mimes=caps.image_mime_types,
            source_name=self.config.provider,
        )

    def _record_line(
        self,
        item: PreparedScoreItem,
        line_doc: dict[str, Any],
        verdict: Verdict,
        *,
        had_error: bool,
        rank_score: float | None,
    ) -> None:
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
            if verdict == "keep" and rank_score is not None:
                self._ranked.append(
                    _RankedEntry(
                        index=item.index,
                        id=item.id,
                        score=rank_score,
                        obj=item.object_field(preview=True),
                        verdict=verdict,
                    )
                )

    def _score_one_sync(
        self, item: PreparedScoreItem
    ) -> tuple[dict[str, Any], Verdict, bool, float | None]:
        try:
            payload_input = self._load_item_input(item)
            request = DecisionRequest(payload_input, self.questions)
            answers = self.client.evaluate(request)
        except (DecisionError, ScorePathError, ValueError, OSError) as exc:
            reason = f"{exc.code}: {exc.message}" if isinstance(exc, DecisionError) else str(exc)
            line: dict[str, Any] = {
                "id": item.id,
                "object": item.object_field(),
                "source": self.source_payload(),
                "status": "error",
                "answers": {},
                "verdict": "review",
                "reasons": [reason],
            }
            return line, "review", True, None

        evaluation = evaluate_item(self.questions, answers, self.rules, rank_by=self.rank_by)
        line = {
            "id": item.id,
            "object": item.object_field(),
            "source": self.source_payload(),
            "status": "scored",
            "answers": serialize_answers(self.questions, answers),
            "verdict": evaluation.verdict,
            "reasons": list(evaluation.reasons),
        }
        if evaluation.score is not None:
            line["score"] = evaluation.score
        return line, evaluation.verdict, evaluation.has_error, evaluation.score

    async def _run(self) -> None:
        # Per-task semaphore capped by source capability (Inspect create_sample_semaphore style).
        limit = max(1, CAPABILITIES[self.config.provider].max_concurrency)
        semaphore = asyncio.Semaphore(limit)

        async def worker(item: PreparedScoreItem) -> None:
            if self.cancel_requested or self._stopped:
                return
            async with semaphore:
                if self.cancel_requested or self._stopped:
                    return
                line, verdict, had_error, rank_score = await asyncio.to_thread(
                    self._score_one_sync, item
                )
                self._record_line(item, line, verdict, had_error=had_error, rank_score=rank_score)

        tasks = [asyncio.create_task(worker(item)) for item in self.items]
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        else:
            self._finish("cancelled" if self.cancel_requested else "finished")

    def _finish(self, final_status: Literal["finished", "cancelled", "interrupted"]) -> None:
        with self._write_lock:
            if self._stopped:
                return
            self._stopped = True
            self.status = final_status
            self.finished_at = time.monotonic()
        self.done.set()
        try:
            self.flush_progress_if_changed()
        except OSError:
            _LOG.warning("Could not write final score status for %s", self.score_id, exc_info=True)
        if self.on_change is not None:
            self.on_change()

    async def stop(self, final_status: Literal["cancelled", "interrupted"]) -> None:
        """Stop issuing new requests, preserve written JSONL lines, and mark terminal status."""
        self.cancel_requested = True
        self._finish(final_status)
        if self._runner is not None and not self._runner.done():
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
        if self._progress_task is not None and not self._progress_task.done():
            self._progress_task.cancel()
            await asyncio.gather(self._progress_task, return_exceptions=True)

    def top_items(self) -> list[ScoreTopItemPayload]:
        if self.top_n is None:
            return []
        with self._write_lock:
            ordered = sorted(self._ranked, key=lambda entry: (-entry.score, entry.index))
            selected = ordered[: self.top_n]
        return [
            {
                "id": entry.id,
                "score": entry.score,
                "object": entry.obj,
                "verdict": entry.verdict,
            }
            for entry in selected
        ]

    def payload(
        self, *, reason: Literal["started", "wait_elapsed", "finished"] | None = None
    ) -> ScoreTaskPayload:
        resolved_reason: Literal["started", "wait_elapsed", "finished"] = (
            "finished" if self.finished else (reason or "wait_elapsed")
        )
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        with self._write_lock:
            result: ScoreTaskPayload = {
                "score_id": self.score_id,
                "status": self.status,
                "reason": resolved_reason,
                "source": self.source_payload(),
                "total": len(self.items),
                "completed": self.completed,
                "counts": self.counts_payload(),
                "errors": self.errors,
                "results_path": str(self.results_path),
                "status_path": str(self.status_path),
                "elapsed_ms": round((end - self.started_at) * 1000),
            }
        if self.finished and self.top_n is not None:
            result["top"] = self.top_items()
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
        self._delivered: set[str] = set()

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
        inbox_key: str | None = None,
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
            inbox_key=inbox_key,
            progress_interval=self._progress_interval,
            on_change=self._on_change,
        )
        self._jobs[score_id] = job
        job.start()
        return job

    def known(self, handle: str) -> bool:
        return handle in self._jobs

    def get(self, score_id: str) -> ScoreJob:
        return self._jobs[score_id]

    def mark_delivered(self, score_id: str) -> None:
        if score_id in self._jobs and self._jobs[score_id].finished:
            self._delivered.add(score_id)

    def delivered(self, score_id: str) -> bool:
        return score_id in self._delivered

    def inbox(self, inbox_key: str | None) -> list[str]:
        """Undelivered score jobs associated with inbox_key."""
        if inbox_key is None:
            return []
        return [
            score_id
            for score_id, job in self._jobs.items()
            if job.inbox_key == inbox_key and score_id not in self._delivered
        ]

    async def wait(self, score_id: str, timeout_seconds: float) -> ScoreJob:
        job = self._jobs[score_id]
        if job.finished or timeout_seconds <= 0:
            return job
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(job.done.wait(), timeout_seconds)
        return job

    async def cancel(self, score_id: str) -> ScoreJob:
        job = self._jobs[score_id]
        if not job.finished:
            await job.stop("cancelled")
        self._delivered.add(score_id)
        return job

    def restart_safe(self) -> bool:
        """Running or undelivered score jobs live in process memory and block relay hot-swaps."""
        return not any(
            not job.finished or score_id not in self._delivered
            for score_id, job in self._jobs.items()
        )

    async def shutdown(self) -> None:
        """Mark all still-running score jobs as interrupted on server exit, preserving results."""
        active = [job for job in self._jobs.values() if not job.finished]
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
    for path in sorted(scores_dir.glob("*.json")):
        if path.is_symlink() or not path.is_file():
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
