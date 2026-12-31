"""Antigravity-specific silent upstream failure classification built on ``acp_core``.

Native error handling adapted from T3 Code's AntigravityTurnOutcome.ts.
Copyright (c) 2026 T3 Tools Inc. Licensed under MIT (LICENSE-t3code.txt).
"""

from __future__ import annotations

import re

from agentnave.acp_core.outcome import classify_failure, reset_at
from agentnave.native_prompts import mask_secrets

_HTTP = re.compile(r'\bError (\d{3})\b|\(code (\d{3})\)|"code"\s*:\s*(\d{3})', re.I)
_BAD_SIGNATURE = re.compile(
    r"invalid .?thinking signature|invalid .?signature.{0,20}thinking|thinking\.signature: Field required",
    re.I,
)


def failure(stop: object, error: str | None) -> tuple[str, str] | None:
    if stop == "cancelled" or (error is None and stop == "end_turn"):
        return classify_failure(stop, error, label="Antigravity")
    text = error or ""
    upper = text.upper()
    http = (
        next((value for value in match.groups() if value), "")
        if (match := _HTTP.search(text))
        else ""
    )
    if stop == "refusal":
        return "BLOCKED", f"Antigravity quota exhausted. {mask_secrets(text)[:16000]}"
    if not ("QUOTA_EXHAUSTED" in upper or "RESOURCE_EXHAUSTED" in upper or http == "429"):
        if http == "403" and "VALIDATION_REQUIRED" in upper:
            return (
                "BLOCKED",
                "Antigravity account verification required (VALIDATION_REQUIRED, HTTP 403)",
            )
        if _BAD_SIGNATURE.search(text):
            return "FAILED", "Antigravity saved conversation has an invalid thinking signature"
    return classify_failure(stop, error, label="Antigravity")


__all__ = ["failure", "reset_at"]
