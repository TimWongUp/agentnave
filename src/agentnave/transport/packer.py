"""Budget complete bodies and their indexes together, keeping receipt metadata intact."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, cast
from uuid import uuid4

from agentnave.transport.sections import MessageIndex, estimate_tokens, index_message

type Detail = Literal["auto", "card", "outline", "full"]
DEFAULT_TOKENS = 12_000


def measure(value: object) -> tuple[int, int]:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(text), estimate_tokens(text)


@dataclass
class Body:
    row: dict[str, object]
    field: str
    index: MessageIndex | None = None
    priority: bool = False
    reference: str | None = None
    mark_full: bool = False
    detail: Detail | None = None
    max_chars: int | None = None
    metadata_prefix: str = ""


def describe(index: MessageIndex, reference: str | None = None) -> dict[str, object]:
    sha = index.content_sha[:8]
    return {
        "content_sha": index.content_sha,
        "head_source": index.head_source,
        "card": index.card,
        "toc": [
            section | ({"ref": f"{reference}#{section['section_id']}@{sha}"} if reference else {})
            for section in index.sections
        ],
        "omitted_sections": [section["section_id"] for section in index.sections],
        "total_chars": index.total_chars,
        "total_lines": index.total_lines,
        **({"capture_incomplete": True} if index.capture_incomplete else {}),
    }


@dataclass
class _Candidate:
    body: Body
    text: str
    size: tuple[int, int]


@dataclass
class _Budget:
    remaining: int
    tokens: int

    def add(
        self,
        row: dict[str, object],
        fields: dict[str, object],
        *,
        item_chars: int | None = None,
    ) -> bool:
        before_chars, before_tokens = measure(row)
        after_chars, after_tokens = measure(row | fields)
        chars, tokens = after_chars - before_chars, after_tokens - before_tokens + 1
        if (
            chars > self.remaining
            or tokens > self.tokens
            or (item_chars is not None and chars > item_chars)
        ):
            return False
        row.update(fields)
        self.remaining -= chars
        self.tokens -= tokens
        return True


def _fields(body: Body, fields: dict[str, object]) -> dict[str, object]:
    return {f"{body.metadata_prefix}{key}": value for key, value in fields.items()}


def _fold(candidate: _Candidate, budget: _Budget, detail: Detail) -> dict[str, object] | None:
    body = candidate.body
    index = body.index or index_message(candidate.text, bool(body.row.get("capture_incomplete")))
    metadata = describe(index, body.reference)

    def place(fields: dict[str, object], delivered: str) -> bool:
        return budget.add(
            body.row,
            _fields(body, fields | {"delivered": delivered}),
            item_chars=body.max_chars,
        )

    if detail != "outline" and place(metadata, "head"):
        return None
    head = {
        key: metadata[key]
        for key in ("content_sha", "head_source", "card", "total_chars", "total_lines")
    }
    # Keep the conclusion of a failed or pending item ahead of its potentially large TOC.
    head_delivered = detail != "outline" and body.priority and place(head, "head")
    if not head_delivered and detail != "card":
        outline = {key: value for key, value in metadata.items() if key != "card"}
        if place(outline, "index"):
            return None
    if not head_delivered:
        head_delivered = detail != "outline" and place(head, "head")
    if not head_delivered and not place({}, "index"):
        # An identity-only budget still reports how the body was delivered.
        body.row.update(_fields(body, {"delivered": "index"}))
    return {
        **({"message_id": body.reference} if body.reference else {}),
        **{
            key: body.row[key]
            for key in (
                "message_id",
                "ref",
                "invocation_id",
                "seat_id",
                "seat",
                "round",
                "kind",
                "line",
            )
            if key in body.row
        },
        "field": body.field,
        **metadata,
    }


def pack(
    envelope: object,
    bodies: list[Body],
    *,
    detail: Detail = "auto",
    max_chars: int | None = None,
    max_chars_per_item: int | None = None,
    max_tokens: int = DEFAULT_TOKENS,
) -> list[dict[str, object]]:
    """Mutate body fields to complete text or metadata. Return overflow index pages."""
    candidates: list[_Candidate] = []
    for body in bodies:
        value = body.row.pop(body.field, None)
        if isinstance(value, str) and value:
            candidates.append(_Candidate(body, value, measure({body.field: value})))
        elif value is not None:
            body.row[body.field] = value
    chars, tokens = measure(envelope)
    budget = _Budget((max_chars if max_chars is not None else 2**31) - chars, max_tokens - tokens)
    overflow: list[dict[str, object]] = []
    for item in sorted(candidates, key=lambda item: (not item.body.priority, item.size[1])):
        body, value = item.body, item.text
        requested = body.detail or detail
        limit = body.max_chars if body.max_chars is not None else max_chars_per_item
        full: dict[str, object] = {body.field: value}
        if (
            body.mark_full
            or requested == "full"
            or max_chars is not None
            or max_chars_per_item is not None
        ):
            full.update(_fields(body, {"delivered": "full"}))
        if (
            requested in ("auto", "full")
            and (limit is None or len(value) <= limit)
            and budget.add(body.row, full)
        ):
            continue
        if (page := _fold(item, budget, requested)) is not None:
            overflow.append(page)
    return overflow


def _page_items(items: list[dict[str, object]]) -> list[dict[str, object]]:
    """Page an oversized TOC at section boundaries, with repeatable offsets."""
    result: list[dict[str, object]] = []
    for item in items:
        if measure(item)[1] <= DEFAULT_TOKENS // 2 or not isinstance(item.get("toc"), list):
            result.append(item)
            continue
        head = {key: value for key, value in item.items() if key not in ("toc", "omitted_sections")}
        result.append(head)
        identity = {key: value for key, value in head.items() if key != "card"}
        for section in cast(list[dict[str, object]], item["toc"]):
            compact = section
            if measure(section)[1] > DEFAULT_TOKENS // 2:
                # The section itself remains addressable even if it has thousands of file refs.
                compact = {key: value for key, value in section.items() if key != "refs"}
            result.append(
                identity | {"toc": [compact], "omitted_sections": [section["section_id"]]}
            )
    return result


class Snapshots:
    """Bounded process-local continuations of history reads and wait deliveries."""

    def __init__(self) -> None:
        self._items: dict[str, tuple[float, str, list[dict[str, object]]]] = {}
        self._pending: set[str] = set()

    def _prune(self) -> None:
        for token, (expires, _, _) in list(self._items.items()):
            if expires < time.monotonic():
                del self._items[token]
                self._pending.discard(token)

    def put(self, owner: str, items: list[dict[str, object]], *, pending: bool = False) -> str:
        self._prune()
        # Only disposable snapshots compete for the history cache. Unread waits
        # are released on delivery or expire after the same ten-minute lifetime.
        while len(self._items) - len(self._pending) >= 32:
            oldest = next(key for key in self._items if key not in self._pending)
            del self._items[oldest]
        token = uuid4().hex
        if pending:
            self._pending.add(token)
        self._items[token] = (
            time.monotonic() + 600,
            owner,
            items if owner.startswith("reports:") else _page_items(items),
        )
        return token

    def received(self, cursor: str) -> None:
        self._pending.discard(cursor.partition(".")[0])

    def contains(self, cursor: str) -> bool:
        self._prune()
        return cursor.partition(".")[0] in self._items

    def restart_safe(self) -> bool:
        self._prune()
        return not self._pending

    def page(
        self,
        owner: str,
        cursor: str,
        *,
        fits: Callable[[list[dict[str, object]]], bool] | None = None,
    ) -> tuple[list[dict[str, object]], str | None]:
        self._prune()
        token, separator, offset = cursor.partition(".")
        found = self._items.get(token)
        if found is None or (separator and (not offset.isdecimal() or len(offset) > 12)):
            raise ValueError("Unknown or expired transport cursor; read by message reference.")
        if found[1] != owner:
            if owner.endswith(":") and found[1].startswith(owner):
                raise ValueError(
                    "This transport cursor requires the same manager_session_id used to create it."
                )
            raise ValueError("Unknown or expired transport cursor; read by message reference.")
        # Offsets are stable and repeatable.
        start = int(offset) if separator else 0
        if start >= len(found[2]):
            raise ValueError("Transport cursor is past the end of the snapshot.")
        end = start
        tokens = 128  # room for the enclosing MCP receipt and cursor
        for item in found[2][start:]:
            if fits is not None:
                if not fits(found[2][start : end + 1]):
                    break
                end += 1
                continue
            cost = measure(item)[1] + 1
            if end > start and tokens + cost > DEFAULT_TOKENS:
                break
            tokens += cost
            end += 1
        if end == start:
            raise ValueError("Transport cursor item exceeds the page budget.")
        following = f"{token}.{end}" if end < len(found[2]) else None
        return found[2][start:end], following
