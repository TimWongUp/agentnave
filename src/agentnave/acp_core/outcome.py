"""Generic ACP turn outcome classification, tool extraction, and token usage parsing.

Error and quota reset classification adapted from T3 Code's AntigravityTurnOutcome.ts.
Copyright (c) 2026 T3 Tools Inc. Licensed under MIT (LICENSE-t3code.txt).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from agentnave.acp_core.connection import Message, obj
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

_TOOL_CATEGORIES: dict[str, str] = {
    "execute": "command",
    "read": "read",
    "edit": "write",
    "search": "search",
}


def tool_name(update: Message) -> str:
    for value in (
        obj(update.get("_meta")).get("toolName"),
        update.get("title"),
        update.get("kind"),
    ):
        if isinstance(value, str):
            name = value.lower().removeprefix("running ").removeprefix("run ").removesuffix("?")
            if re.fullmatch(r"[a-z_][a-z0-9_]{0,63}", name):
                return name
    return "tool"


def tool_category(kind: str) -> str:
    return _TOOL_CATEGORIES.get(kind, "tool")


@dataclass
class Tool:
    name: str = "tool"
    kind: str = ""
    status: str = ""
    raw_input: object = None

    def update(self, data: Message) -> None:
        if data.get("title") or data.get("_meta") or self.name == "tool":
            name = tool_name(data)
            if name != "tool":
                self.name = name
        if isinstance(kind := data.get("kind"), str):
            self.kind = kind
        if isinstance(status := data.get("status"), str):
            self.status = status
        if data.get("rawInput") is not None:
            self.raw_input = data["rawInput"]


def extract_usage(update: Message) -> dict[str, int | float] | None:
    """Extract real token usage fields from an ACP ``usage_update`` payload.

    Context-window occupancy fields (e.g. ``size`` / ``used``) are ignored so
    non-token window telemetry is never misreported as token usage.
    """
    raw_usage = obj(update.get("usage")) or update
    parsed_usage: dict[str, int | float] = {}
    for dst, keys in (
        ("input_tokens", ("input_tokens", "inputTokens")),
        ("output_tokens", ("output_tokens", "outputTokens")),
        ("cached_input_tokens", ("cached_input_tokens", "cachedInputTokens")),
        ("reasoning_output_tokens", ("reasoning_output_tokens", "reasoningOutputTokens")),
        ("total_tokens", ("total_tokens", "totalTokens")),
    ):
        for key in keys:
            val = raw_usage.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                parsed_usage[dst] = val
                break
    for key in ("cost_usd", "costUSD"):
        val = raw_usage.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            parsed_usage["cost_usd"] = float(val)
            break
    return parsed_usage or None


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


def classify_failure(
    stop: object, error: str | None, *, label: str = "ACP"
) -> tuple[str, str] | None:
    if stop == "cancelled":
        return "CANCELLED", f"{label} cancelled the turn"
    if error is None and stop == "end_turn":
        return None
    text = error or ""
    upper = text.upper()
    http = (
        next((value for value in match.groups() if value), "")
        if (match := _HTTP.search(text))
        else ""
    )
    if "QUOTA_EXHAUSTED" in upper or "RESOURCE_EXHAUSTED" in upper or http == "429":
        return "BLOCKED", f"{label} quota exhausted. {mask_secrets(text)[:16000]}"
    if stop == "refusal":
        detail = mask_secrets(" ".join(text.split()))[:400]
        return "FAILED", f"{label} refused the turn: {detail}".rstrip(": ")
    if error is not None:
        http_label = f" (HTTP {http})" if http else ""
        detail = mask_secrets(" ".join(text.split()))[:400]
        return "FAILED", f"{label} upstream error{http_label}: {detail}".rstrip(": ")
    return "FAILED", f"{label} stopped: {stop!r}"
