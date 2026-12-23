"""Public task observations. The only conversion from adapter hints to the v1 wire format."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TypedDict

from agentnave.models import ProviderActivity
from agentnave.native_prompts import (
    ASSIGNMENT_KEY_END,
    SECRET_KEY_WORDS,
    mask_secrets,
    mask_values,
    secret_forms,
)


@dataclass(frozen=True, slots=True)
class Update:
    kind: str
    item_id: str = ""
    op: str = "point"
    state: str = ""
    data: Mapping[str, object] = field(default_factory=dict[str, object])


class TimelineEvent(TypedDict):
    v: int
    conversation_id: str
    task_id: str
    turn_index: int
    seq: int
    at: str
    provider: str
    kind: str
    item_id: str
    op: str
    state: str
    data: dict[str, object]


# Never accept an arbitrary adapter payload, even for diagnostics or thinking.
_FIELDS = {
    "assistant": ("text",),
    "thinking": ("duration_ms",),
    "tool": ("category", "name", "exit_code", "duration_ms"),
    "file": ("path", "action", "additions", "deletions"),
    "plan": ("title",),
    "phase": ("phase", "pending_asks"),
    "usage": ("input_tokens", "output_tokens", "total_tokens", "scope"),
    "error": ("code",),
    "gap": ("reason",),
}
_ENUMS = {
    "category": {"command", "mcp", "search", "read", "write", "tool", "file", "other"},
    "action": {"read", "write", "add", "delete", "update", "rename"},
    "phase": {"executing", "waiting_children", "processing_updates", "waiting_answer", "finished"},
    "scope": {"message", "turn", "cumulative", "delta", "session"},
    "code": {"provider_failed", "retrying", "tool_failed", "interrupted"},
    "reason": {"overflow", "truncated", "file_limit", "observation_failed"},
}
_STATES = {"", "running", "waiting", "succeeded", "failed", "cancelled", "interrupted", "unknown"}
_OPS = {"start", "append", "update", "finish", "point"}
# Do not display env assignments even when an assistant quotes a shell session.
_ENV_KEY = r"[A-Z_][A-Z0-9_]+"
_SECRET_KEY = rf"(?i:(?=[\w-]*?(?:{SECRET_KEY_WORDS}))[\w-]++)"
_ASSIGN = re.compile(rf"(?<![\w-])(?:{_ENV_KEY}[ \t]*=|{_SECRET_KEY}[ \t]*[=:])[^\n]*")
_PENDING_KEY = re.compile(
    rf"(?<![\w-])(?:{_ENV_KEY}[ \t]*|{_SECRET_KEY}{ASSIGNMENT_KEY_END}(?P<separator>[=:]\s*)?|(?P<scheme>(?i:bearer|basic))\s*)\Z"
)
_PEM = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:(-----END [A-Z ]*PRIVATE KEY-----)|\Z)", re.I | re.S
)
_BOUNDARY = re.compile(r"[\s。！？，；]")


def safe_prefix(text: str, secrets: tuple[str, ...]) -> int:
    """Commit complete tokens only. Never reuse a masked offset against changing raw input."""
    cut = len(text)
    blocks = list(_PEM.finditer(text))
    forms = tuple(secret_forms(secrets))
    while cut:
        # With a folded Authorization header, retaining "Bearer" can expose a
        # second pending boundary at the key. Recheck every retreat, including that one.
        before = cut
        line = text.rfind("\n", 0, cut) + 1
        tail = text[line:cut]
        if _ASSIGN.search(tail) or any(mark in tail for mark in ("://", '"', "'", "-----")):
            cut = line
        else:
            cut = max((m.end() for m in _BOUNDARY.finditer(text, line, cut)), default=line)
        # An already observed word after a bare key rules out an assignment.
        # Do not rescan a long run of uppercase words one word at a time.
        match = _PENDING_KEY.search(text, 0, cut)
        if match and (
            match["separator"] or match["scheme"] or cut == len(text) or not text[cut].isalnum()
        ):
            cut = match.start()
        # Never split a complete credential either. The candidate may sit inside an
        # earlier block when the last line contains only its closing delimiter.
        for block in blocks:
            if block.start() < cut and (cut < block.end() or not block[1]):
                cut = block.start()
                break
        for form in forms:
            start = text.find(form[0], max(0, cut - len(form) + 1), cut)
            while start >= 0:
                if text.startswith(form, start) or form.startswith(text[start:]):
                    cut = start
                    break
                start = text.find(form[0], start + 1, cut)
        # A literal may have moved the boundary back into another token or assignment.
        if before == cut:
            break
    return cut


def public_text(value: str, secrets: tuple[str, ...]) -> str:
    return _ASSIGN.sub("****", mask_secrets(mask_values(value, secrets)))


def _field(key: str, value: object, secrets: tuple[str, ...]) -> str | int | None:
    if key in _ENUMS:
        return value if isinstance(value, str) and value in _ENUMS[key] else None
    if key not in {"title", "text", "path", "name"}:
        if type(value) is int and -(2**53) < value < 2**53 and (value >= 0 or key == "exit_code"):
            return value
        return None
    if not isinstance(value, str):
        return None
    if key == "name" and not re.fullmatch(r"[\w.:-]{1,100}", value):
        return None
    if key == "path":
        value = value.replace("\\", "/")
        if (
            len(value) > 512
            or not re.fullmatch(r"[\w./ -]+", value)
            or {"", ".."} & set(value.split("/"))
        ):
            return None
    clean = public_text(value, secrets)
    return clean[:256] if key == "title" else clean


@dataclass(frozen=True, slots=True)
class Task:
    conversation_id: str
    task_id: str
    provider: str
    turn_index: int = 1

    def event(self, seq: int, update: Update, secrets: tuple[str, ...] = ()) -> TimelineEvent:
        if update.op not in _OPS or update.state not in _STATES:
            raise ValueError("unknown timeline operation or state")
        data: dict[str, object] = {
            key: value
            for key in _FIELDS[update.kind]
            if (value := _field(key, update.data.get(key), secrets)) is not None
        }
        # Native correlation keys can contain paths, account names or other private data.
        key = (
            hashlib.sha256(update.item_id.encode(errors="replace")).hexdigest()[:24]
            if update.item_id
            else str(seq)
        )
        return TimelineEvent(
            v=1,
            conversation_id=self.conversation_id,
            task_id=self.task_id,
            turn_index=self.turn_index,
            seq=seq,
            at=datetime.now(UTC).isoformat(timespec="milliseconds"),
            provider=self.provider,
            kind=update.kind,
            item_id=f"{update.kind}:{key}",
            op=update.op,
            state=update.state,
            data=data,
        )


def from_activity(activity: ProviderActivity | None) -> tuple[Update, ...]:
    if activity is None:
        return ()
    state = (activity.state or "").lower()
    if activity.kind == "tool":
        if state in {"completed", "success", "succeeded", "done", "finished"}:
            state = "succeeded"
        elif state in {"failed", "error", "denied", "rejected"}:
            state = "failed"
        elif state not in {"cancelled", "interrupted"}:
            state = "running" if activity.tool_call_id else "unknown"
        op = "point" if not activity.tool_call_id else "start" if state == "running" else "finish"
        return (
            Update("tool", activity.tool_call_id or "", op, state, {"name": activity.tool_name}),
        )
    if activity.kind == "message" and activity.public_output:
        return (
            Update(
                "assistant",
                op="append" if activity.message_delta else "finish",
                data={"text": activity.public_output},
            ),
        )
    if state == "reasoning":
        return (Update("thinking", op="start", state="running"),)
    if activity.blocking_error or state in {"error", "failed", "turn.failed", "retrying"}:
        return (
            Update(
                "error",
                state="failed",
                data={"code": "retrying" if state == "retrying" else "provider_failed"},
            ),
        )
    return ()
