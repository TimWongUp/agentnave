"""One line per seat pick in data_root/seat-picks/<local date>.jsonl, for the tray to show
(ADR-0150). A pick that calls the decision model first writes a `running` line and later its
result under the same id. Only the task summary is kept, never the prompt, keys or sign-ins. A
failed write is logged and never changes the pick."""

from __future__ import annotations

import json
import logging
import math
import os
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

SEAT_PICKS_DIR = "seat-picks"
_SUMMARY_MAX = 80
_LOG = logging.getLogger(__name__)

type Outcome = Literal["running", "picked", "unavailable", "failed"]
type CandidateStatus = Literal["skipped", "first", "backup"]
type BlockedBy = Literal["quota", "cooldown", "frozen", "limit", "t3"]


class PickCandidate(TypedDict):
    provider: str | None
    instance: str | None
    model: str | None
    effort: str | None
    account: str | None
    status: CandidateStatus
    reason: str | None
    resets_at: int | None
    by: BlockedBy | None
    # The candidate's configured share of a random draw, kept only when it is not 1.
    weight: NotRequired[int]


class PickSeat(TypedDict):
    id: str
    name: str
    kind: str
    probability: float | None
    candidates: list[PickCandidate]


class PickDecider(TypedDict):
    source: str
    model: str


class PickError(TypedDict):
    code: str
    message: str


class SeatPick(TypedDict):
    version: int
    id: str
    at: int
    host: str | None
    mode: Literal["agn", "t3"]
    access: Literal["read", "write"]
    task: str
    decider: PickDecider | None
    outcome: Outcome
    error: PickError | None
    picked: str | None
    seats: list[PickSeat]


def summarize(text: str) -> str:
    """The task as receipts and records show it: one line, clipped."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= _SUMMARY_MAX:
        return collapsed
    return collapsed[: _SUMMARY_MAX - 1] + "…"


def millis(moment: datetime | None) -> int | None:
    return None if moment is None else int(moment.timestamp() * 1000)


def candidate(
    *,
    provider: str | None,
    model: str | None,
    status: CandidateStatus,
    instance: str | None = None,
    effort: str | None = None,
    account: str | None = None,
    reason: str | None = None,
    resets_at: datetime | None = None,
    by: BlockedBy | None = None,
    weight: int = 1,
) -> PickCandidate:
    row: PickCandidate = {
        "provider": provider,
        "instance": instance,
        "model": model,
        "effort": effort or None,
        "account": account,
        "status": status,
        "reason": reason,
        "resets_at": millis(resets_at),
        "by": by,
    }
    if weight != 1:
        row["weight"] = weight
    return row


def append(
    *,
    host: str | None,
    mode: Literal["agn", "t3"],
    access: Literal["read", "write"],
    task: str,
    decider: tuple[str, str] | None,
    outcome: Outcome,
    seats: Sequence[PickSeat],
    picked: str | None = None,
    error: tuple[str, str] | None = None,
    pick_id: str | None = None,
    root: Path | None = None,
) -> str:
    """Append one line to today's file and return its id; never raises. pick_id: the id of the
    `running` line this result ends."""
    from agentnave.members import data_root

    pick_id = pick_id or uuid.uuid4().hex
    try:
        now = datetime.now(UTC)
        line: SeatPick = {
            "version": 1,
            "id": pick_id,
            "at": millis(now) or 0,
            "host": host,
            "mode": mode,
            "access": access,
            "task": summarize(task),
            "decider": {"source": decider[0], "model": decider[1]} if decider else None,
            "outcome": outcome,
            "error": {"code": error[0], "message": error[1]} if error else None,
            "picked": picked,
            # A probability JSON cannot hold (NaN, infinity) is recorded as unknown.
            "seats": [
                {
                    **seat,
                    "probability": seat["probability"]
                    if seat["probability"] is not None and math.isfinite(seat["probability"])
                    else None,
                }
                for seat in seats
            ],
        }
        folder = (data_root() if root is None else root) / SEAT_PICKS_DIR
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / f"{date.today().isoformat()}.jsonl"
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        data = (json.dumps(line, ensure_ascii=False, allow_nan=False) + "\n").encode()
        descriptor = os.open(path, flags, 0o600)
        try:
            # One write of the whole line, so concurrent services never interleave lines.
            os.write(descriptor, data)
        finally:
            os.close(descriptor)
    except Exception:
        # A record is never worth failing the pick over.
        _LOG.warning("Could not record a seat pick", exc_info=True)
    return pick_id
