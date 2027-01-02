"""Provider-neutral, invocation-local native prompt channel and audit records."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, NotRequired, TypedDict, cast


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


MASK = "****"
# The value after a secret-looking key, in shell (KEY=v), header (Key: v) and JSON ("key": "v").
# Whole keys are matched once each and checked for a secret word, so the scan stays linear and
# a long key name is still recognized. A quoted value, JSON-escaped or not, is hidden up to the
# same unescaped quote, or to the end of the line when that quote never comes.
SECRET_KEY_WORDS = (
    r"token|password|passwd|secret|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"credential|authorization|cookie"
)
_SECRET_KEY = re.compile(SECRET_KEY_WORDS, re.I)
ASSIGNMENT_KEY_END = r"""(?:\\?["'])?\s*"""
_ASSIGNMENT = re.compile(rf"(?<![\w-])([\w-]++){ASSIGNMENT_KEY_END}[=:]\s*")
_SECRET_VALUE = re.compile(
    r"(?i)(\\?[\"'])[^\n]+?(?=(?<!\\)\1|\n|$)|((?:bearer|basic)\s+)?[^\s\"'\\,;]{4,}"
)
_SECRET_TOKENS = re.compile(
    r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"
    r"|\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bAKIA[0-9A-Z]{16}\b|\b[rsp]k_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|\beyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|(?<=://)[^/\s:@\"']+:[^/\s@\"']+(?=@)",
    re.DOTALL,
)
_SECRET_ENV_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|KEY|CREDENTIAL|AUTH", re.I)
_EPHEMERAL_SECRETS: set[str] = set()


def register_ephemeral_secret(value: str) -> None:
    """Register an invocation-scoped secret so mask_secrets always hides it without touching os.environ."""
    if len(value) >= 8:
        _EPHEMERAL_SECRETS.add(value)


def unregister_ephemeral_secret(value: str) -> None:
    """Stop tracking a revoked invocation secret."""
    _EPHEMERAL_SECRETS.discard(value)


def _mask_nested(value: object, secrets: tuple[str, ...]) -> object:
    if isinstance(value, str):
        return mask_values(value, secrets)
    if isinstance(value, list):
        return [_mask_nested(item, secrets) for item in cast(list[object], value)]
    if isinstance(value, dict):
        return {k: _mask_nested(v, secrets) for k, v in cast(dict[str, object], value).items()}
    return value


def mask_values(text: str, values: Iterable[str]) -> str:
    """Replace exact and JSON-escaped forms of explicit secret values with MASK."""
    for value in sorted({v for v in values if len(v) >= 6}, key=len, reverse=True):
        for form in _encoded_forms(value):
            text = text.replace(form, MASK)
    return text


def secret_forms(values: Iterable[str] = ()) -> Iterable[str]:
    """Literal and escaped forms that a stream boundary must not split."""
    for value in values:
        if len(value) >= 6:
            yield from _encoded_forms(value)
    for value in tuple(_EPHEMERAL_SECRETS):
        yield from _encoded_forms(value)
    for name, value in os.environ.items():
        if len(value) >= 8 and _SECRET_ENV_NAME.search(name):
            yield from _encoded_forms(value)


def mask_secrets(text: str) -> str:
    """Hide credentials in subagent-written prompt content before anyone sees or saves it; the
    CLI still runs the original input."""
    for form in secret_forms():
        text = text.replace(form, MASK)
    return _mask_assigned(_SECRET_TOKENS.sub(MASK, text))


def _encoded_forms(value: str) -> list[str]:
    """The value as written, and JSON-escaped up to four levels deep in any mix of ASCII and
    UTF-8 escaping (tool input arrives JSON-encoded, and commands may carry JSON of their own),
    longest first. Deliberate obfuscation such as base64 stays out of reach."""
    forms, level = {value}, {value}
    for _ in range(4):
        level = {json.dumps(f, ensure_ascii=a)[1:-1] for f in level for a in (False, True)}
        forms |= level
    return sorted(forms, key=len, reverse=True)


def _mask_assigned(text: str) -> str:
    parts: list[str] = []
    end = 0
    for key in _ASSIGNMENT.finditer(text):
        if key.start() < end or not _SECRET_KEY.search(key.group(1)):
            continue
        value = _SECRET_VALUE.match(text, key.end())
        if value is None:
            continue
        parts.append(text[end : key.end()] + (value.group(1) or value.group(2) or "") + MASK)
        end = value.end()
    parts.append(text[end:])
    return "".join(parts)


# A receipt shows the start of a long tool input; the rest goes to an attachment. The second
# limit keeps one prompt event far below the supervisor's event limit.
PROMPT_PREVIEW_CHARS = 4000
PROMPT_INPUT_CHARS = 200_000


def prompt_input(raw: object) -> dict[str, object]:
    """The tool input fields of a helper's prompt event."""
    # Masked whole before any cut: a cut secret is no longer recognizable.
    text = mask_secrets(json.dumps(raw, ensure_ascii=False))
    fields: dict[str, object] = {"tool_input": text[:PROMPT_INPUT_CHARS]}
    if len(text) > PROMPT_INPUT_CHARS:
        fields["tool_input_chars"] = len(text)
    return fields


def readable_input(text: str) -> str:
    """The exact text with line breaks added after escaped ones and in very long runs, because
    file readers cut long lines."""
    return "\n".join(re.findall(r".{0,998}?\\n|.{1,1000}", text, re.DOTALL))


class TruncatedInput(TypedDict):
    shown_chars: int
    total_chars: int
    attachment_path: NotRequired[str]
    attachment_chars: NotRequired[int]  # only when the attachment is cut too
    note: NotRequired[str]


class PromptPayload(TypedDict):
    prompt_id: str
    kind: Literal["permission", "question"]
    tool_name: str
    tool_input_truncated: NotRequired[TruncatedInput]
    tool_input: str
    questions: NotRequired[list[dict[str, object]]]
    created_at: str
    content_source: Literal["subagent_data"]


_READ_ATTACHMENT = (
    "tool_input is cut. Read all of attachment_path (secrets masked, line breaks added) before "
    "allowing; if you cannot, deny or ask the user."
)
_INPUT_UNAVAILABLE = (
    "tool_input is cut and its full text is unavailable. Deny with a reason asking for a smaller "
    "call, or ask the user."
)


@dataclass
class NativePrompt:
    prompt_id: str
    kind: Literal["permission", "question"]
    tool_name: str
    tool_input: str = ""
    questions: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    created_at: str = field(default_factory=timestamp)
    status: Literal["pending", "answered", "closed"] = "pending"
    answer: dict[str, object] | None = None
    closed_at: str | None = None
    notified: bool = False
    # Length before any cut, when the helper already cut the input.
    input_chars: int = 0
    # The masked input beyond the preview, held until its attachment is written.
    full_input: str = field(default="", init=False, repr=False)
    truncated: TruncatedInput | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        # Mask before cutting: a cut can split a secret the mask would no longer recognize.
        text = mask_secrets(self.tool_input)
        self.tool_input = text[:PROMPT_PREVIEW_CHARS]
        total = max(self.input_chars, len(text))
        if total > len(self.tool_input):
            self.full_input = text
            self.truncated = {"shown_chars": len(self.tool_input), "total_chars": total}

    def scrub_secrets(self, secrets: Iterable[str]) -> None:
        """Mask invocation-scoped private secrets from preview, full attachment text, and questions."""
        values = tuple(secrets)
        if not values:
            return
        if self.full_input:
            text = mask_values(self.full_input, values)
            self.tool_input = text[:PROMPT_PREVIEW_CHARS]
            total = max(self.input_chars, len(text))
            if total > len(self.tool_input):
                self.full_input = text
                self.truncated = {"shown_chars": len(self.tool_input), "total_chars": total}
            else:
                self.full_input = ""
                self.truncated = None
        else:
            self.tool_input = mask_values(self.tool_input, values)
        if self.questions:
            self.questions = [
                cast(dict[str, object], _mask_nested(q, values)) for q in self.questions
            ]

    def input_saved(self, path: str) -> None:
        assert self.truncated is not None
        self.truncated["attachment_path"] = path
        if len(self.full_input) < self.truncated["total_chars"]:
            self.truncated["attachment_chars"] = len(self.full_input)
        self.full_input = ""

    def payload(self) -> PromptPayload:
        result: PromptPayload = {
            "prompt_id": self.prompt_id,
            "kind": self.kind,
            "tool_name": self.tool_name,
            "tool_input": self.tool_input,
            "created_at": self.created_at,
            "content_source": "subagent_data",
        }
        if self.truncated is not None:
            whole = "attachment_path" in self.truncated and "attachment_chars" not in self.truncated
            result["tool_input_truncated"] = {
                **self.truncated,
                "note": _READ_ATTACHMENT if whole else _INPUT_UNAVAILABLE,
            }
        if self.kind == "question":
            result["questions"] = self.questions
        return result

    def history(self) -> dict[str, object]:
        return {
            **self.payload(),
            **({"tool_input_truncated": self.truncated} if self.truncated is not None else {}),
            "status": self.status,
            "answer": self.answer,
            "closed_at": self.closed_at,
        }


def prompt_from_event(event: dict[str, object]) -> NativePrompt | None:
    """A helper's stdout prompt event (ADR-0057); anything else or malformed is not one."""
    if event.get("type") not in ("agentnave_prompt", "agentnave_prompt_closed"):
        return None
    prompt_id, kind = event.get("prompt_id"), event.get("kind")
    if (
        not isinstance(prompt_id, str)
        or len(prompt_id) != 32
        or any(c not in "0123456789abcdef" for c in prompt_id)
    ):
        return None
    if event.get("type") == "agentnave_prompt_closed":
        return NativePrompt(prompt_id, "permission", "", status="closed")
    if kind not in ("permission", "question"):
        return None
    questions = event.get("questions")
    chars = event.get("tool_input_chars")
    return NativePrompt(
        prompt_id,
        "question" if kind == "question" else "permission",
        str(event.get("tool_name", ""))[:200],
        str(event.get("tool_input", "")),
        [
            cast(dict[str, object], q) if isinstance(q, dict) else {}
            for q in cast(list[object], questions)
        ]
        if isinstance(questions, list)
        else [],
        input_chars=chars if isinstance(chars, int) else 0,
    )


def encode_answer(answer: dict[str, object]) -> bytes:
    """One answer line for the helper's stdin."""
    return (json.dumps({"type": "agentnave_answer", **answer}, ensure_ascii=False) + "\n").encode()


def validate_answer(
    prompt: NativePrompt, decision: str | None, reason: str | None, answers: dict[str, str] | None
) -> None:
    if reason is not None and (len(reason) > 500 or not reason.isprintable()):
        raise ValueError("reason must be a single printable line of at most 500 characters")
    if prompt.kind == "permission":
        if decision not in ("allow", "deny") or answers is not None:
            raise ValueError("permission prompts require decision=allow/deny and no answers")
    else:
        questions = {str(q.get("question")) for q in prompt.questions}
        if decision is not None or reason is not None or not answers or set(answers) != questions:
            raise ValueError(
                "question prompts require answers for exactly the listed questions, without decision/reason"
            )
        if any(not value.strip() or len(value) > 4000 for value in answers.values()):
            raise ValueError("each answer must contain 1–4000 characters")


@dataclass
class PromptChannel:
    prompts: dict[str, NativePrompt] = field(default_factory=dict[str, NativePrompt])
    writer: asyncio.StreamWriter | None = None
    encode: Callable[[dict[str, object]], bytes] | None = None
    changed: Callable[[], None] | None = None

    def receive(self, prompt: NativePrompt) -> bool:
        existing = self.prompts.get(prompt.prompt_id)
        if existing is not None:
            if prompt.status == "closed" and existing.status == "pending":
                existing.status, existing.closed_at = "closed", timestamp()
                try:
                    self.save()
                except OSError:
                    logging.getLogger(__name__).exception("Could not save native prompt closure")
            return False
        if prompt.status != "pending":
            return False
        self.prompts[prompt.prompt_id] = prompt
        try:
            self.save()
        except OSError:
            logging.getLogger(__name__).exception(
                "Could not save native prompt; answer will retry persistence"
            )
        return True

    def pending(self) -> list[NativePrompt]:
        return [p for p in self.prompts.values() if p.status == "pending"]

    def take(self) -> NativePrompt | None:
        for prompt in self.pending():
            if not prompt.notified:
                prompt.notified = True
                return prompt
        return None

    def save(self) -> None:
        if self.changed is not None:
            self.changed()

    async def answer(
        self,
        prompt_id: str,
        decision: str | None,
        reason: str | None,
        answers: dict[str, str] | None,
        *,
        cancel: bool = False,
    ) -> NativePrompt:
        prompt = self.prompts.get(prompt_id)
        if prompt is None:
            raise ValueError(f"unknown prompt_id: {prompt_id}")
        if prompt.status != "pending":
            raise ValueError(
                f"prompt {prompt_id} is already {prompt.status}; it can only be answered once"
            )
        if not cancel:
            validate_answer(prompt, decision, reason, answers)
        writer, encode = self.writer, self.encode
        if writer is None or writer.is_closing() or encode is None:
            raise ValueError("native prompt channel is closed")
        reply: dict[str, object] = {"prompt_id": prompt_id, "decision": decision or "allow"}
        if reason is not None:
            reply["message"] = reason
        if answers is not None:
            reply["answers"] = answers
        data = encode(reply)
        prompt.status = "answered"
        # The raw boss chat ID never reaches disk (ADR-0033); the workspace already names it.
        prompt.answer = {
            **reply,
            "actor": "service_cancel" if cancel else "boss",
            "answered_at": timestamp(),
        }
        try:
            self.save()  # Persist the decision before it can execute a tool.
        except OSError:
            if not cancel:
                prompt.status, prompt.answer = "pending", None
                raise
            logging.getLogger(__name__).exception(
                "Could not save cancellation; retaining audit for final save"
            )
        try:
            writer.write(data)  # Claim before yielding: concurrent answers cannot both send.
            await writer.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            prompt.status, prompt.closed_at = "closed", timestamp()
            self.save()
            raise ValueError("native prompt channel closed while sending the answer") from exc
        return prompt

    def close(self) -> None:
        # The channel borrows stdin for one turn. Its supervisor or the warm pool
        # owns the pipe and may use it again for another turn after this one ends.
        self.writer = None
        for prompt in self.pending():
            prompt.status, prompt.closed_at = "closed", timestamp()
        if self.prompts:
            try:
                self.save()
            except OSError:
                logging.getLogger(__name__).exception("Could not save native prompt closure")
