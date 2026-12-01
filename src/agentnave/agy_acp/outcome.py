"""Classify silent upstream failures and quota resets.

Native error handling adapted from T3 Code's AntigravityTurnOutcome.ts.
Copyright (c) 2026 T3 Tools Inc. Licensed under MIT (LICENSE-t3code.txt).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from agentnave.native_prompts import mask_secrets

_DURATION = r"(?:\d+(?:\.\d+)?(?:ns|us|µs|μs|ms|h|m|s))+"
_RESET_TIME = re.compile(r'\bquotaResetTimeStamp["\s]*:\s*"?([^\s\]",}]+)', re.I)
_DELAYS = (
    re.compile(rf'\b{key}["\s]*:\s*"?({_DURATION})(?![\w.]|\.\d)', re.I)
    for key in ("quotaResetDelay", "retryDelay")
)
_RESET_DELAYS = (*_DELAYS, re.compile(rf"\bResets in ({_DURATION})(?!\w|\.\d)", re.I))
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ns|us|µs|μs|ms|h|m|s)")
_SECONDS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600}
_HTTP = re.compile(r'\bError (\d{3})\b|\(code (\d{3})\)|"code"\s*:\s*(\d{3})', re.I)
_BAD_SIGNATURE = re.compile(
    r"invalid .?thinking signature|invalid .?signature.{0,20}thinking|thinking\.signature: Field required",
    re.I,
)


def reset_at(text: str, now: datetime) -> datetime | None:
    for match in _RESET_TIME.finditer(text):
        try:
            stamp = datetime.fromisoformat(match[1])
            if stamp.tzinfo is not None and stamp > now:
                return stamp
        except (ValueError, OverflowError):
            continue
    for pattern in _RESET_DELAYS:
        if match := pattern.search(text):
            try:
                delay = sum(
                    float(amount) * _SECONDS[unit]
                    for amount, unit in _DURATION_PART.findall(match[1])
                )
                if delay > 0:
                    return now + timedelta(seconds=delay)
            except (OverflowError, ValueError):
                continue
    return None


def failure(stop: object, error: str | None) -> tuple[str, str] | None:
    if stop == "cancelled":
        return "CANCELLED", "Antigravity cancelled the turn"
    if error is None and stop == "end_turn":
        return None
    text = error or ""
    upper = text.upper()
    http = (
        next((value for value in match.groups() if value), "")
        if (match := _HTTP.search(text))
        else ""
    )
    if (
        stop == "refusal"
        or "QUOTA_EXHAUSTED" in upper
        or "RESOURCE_EXHAUSTED" in upper
        or http == "429"
    ):
        # Keep reset evidence in the result while giving health classification a stable quota marker.
        return "BLOCKED", f"Antigravity quota exhausted. {mask_secrets(text)[:16000]}"
    if http == "403" and "VALIDATION_REQUIRED" in upper:
        return (
            "BLOCKED",
            "Antigravity account verification required (VALIDATION_REQUIRED, HTTP 403)",
        )
    if _BAD_SIGNATURE.search(text):
        return "FAILED", "Antigravity saved conversation has an invalid thinking signature"
    if error is not None:
        label = f" (HTTP {http})" if http else ""
        detail = mask_secrets(" ".join(text.split()))[:400]
        return "FAILED", f"Antigravity upstream error{label}: {detail}".rstrip(": ")
    return "FAILED", f"Antigravity stopped: {stop!r}"
