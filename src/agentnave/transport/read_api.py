"""History query routing and workspace authorization."""

from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING, Literal, cast

from agentnave.transport.artifacts import artifact_row
from agentnave.transport.packer import DEFAULT_TOKENS, Body, Snapshots, describe, measure, pack
from agentnave.transport.references import check_version, extract, parse_reference
from agentnave.transport.search import search_sources
from agentnave.transport.sections import estimate_tokens

if TYPE_CHECKING:
    from agentnave.conversations import Conversations

type HistoryMode = Literal["timeline", "index", "artifacts"]
type HistoryScope = Literal["conversation", "workspace"]


@dataclass(frozen=True)
class HistoryQuery:
    conversation_id: str | None
    mode: HistoryMode
    scope: HistoryScope
    manager_session_id: str | None
    refs: list[str] | None
    query: str | None
    file_filter: str | None
    regex: bool
    since_round: int
    limit: int | None

    @property
    def searching(self) -> bool:
        return self.query is not None or self.file_filter is not None


def reading_scope(conversations: Conversations, session: str | None) -> set[str]:
    workspace = conversations.reading_workspace(session)
    if workspace is None:
        return set()
    return {
        workspace,
        *conversations.db.linked_sources(workspace, conversations.boss_key_of(session)),
    }


def _allowed(
    conversations: Conversations, args: HistoryQuery
) -> tuple[dict[str, tuple[bool, str | None]], set[str], list[str]]:
    scope = reading_scope(conversations, args.manager_session_id)
    own = conversations.reading_workspace(args.manager_session_id)
    if args.scope == "workspace" and own is None:
        raise ValueError("Workspace history requires a known manager_session_id")
    if args.conversation_id is None:
        if args.refs is not None:
            return {}, scope, []
        return {}, scope, conversations.db.conversations_in_workspaces(scope)
    key = args.conversation_id
    exists, owner = conversations.db.conversation_workspace(key)
    if not exists:
        raise ValueError("Unknown or inaccessible conversation_id")
    if owner not in scope:
        if args.scope == "conversation" and own is None and owner is None:
            return {key: (True, None)}, scope, [key]
        if own is None and owner is not None:
            raise ValueError("This conversation belongs to a workspace; pass manager_session_id")
        raise ValueError("Unknown or inaccessible conversation_id")
    return {key: (True, owner)}, scope, [key]


def _references(
    conversations: Conversations,
    args: HistoryQuery,
    owners: dict[str, tuple[bool, str | None]],
    scope: set[str],
) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    seen = dict(owners)
    for value in args.refs or []:
        ref = parse_reference(value)
        key = ref.conversation_id
        if args.conversation_id is not None and key != args.conversation_id:
            raise ValueError("Reference is outside the requested conversation")
        if key not in seen:
            seen[key] = conversations.db.conversation_workspace(key)
        exists, owner = seen[key]
        if not exists or (
            owner not in scope and not (owner is None and key == args.conversation_id and not scope)
        ):
            if not scope and exists and owner is not None:
                raise ValueError(
                    "This conversation belongs to a workspace; pass manager_session_id"
                )
            raise ValueError("Unknown or inaccessible message reference")
        source = next(conversations.db.public_sources(key, ref.message_id), None)
        if source is None:
            raise ValueError(f"Unknown or inaccessible message reference {ref.message_id}")
        index = conversations.db.message_index(*source[:3])
        check_version(ref, index)
        first, last, text = extract(source.text, index, ref.anchor)
        results.append(
            {
                "message_id": source.message_id,
                "conversation_id": key,
                "kind": source.kind,
                "status": source.status,
                "line_start": first,
                "line_end": last,
                "content_sha": index.content_sha,
                "text": text,
                **({"capture_incomplete": True} if source.capture_incomplete else {}),
            }
        )
    return results


# Text tokens per ref piece; with its metadata a piece always fits one cursor page.
_PIECE_TOKENS = DEFAULT_TOKENS // 2


def _text_tokens(text: str) -> int:
    return estimate_tokens(json.dumps(text, ensure_ascii=False)[1:-1]) + 1


def _ref_pieces(item: dict[str, object]) -> list[dict[str, object]]:
    """One ref, or its text in consecutive line-aligned pieces that join back to it exactly.
    A single line longer than a piece is cut by characters and keeps its line number."""
    text = cast(str, item["text"])
    if _text_tokens(text) <= _PIECE_TOKENS:
        return [item]
    spans: list[tuple[int, int, str]] = []
    line = cast(int, item["line_start"]) or 1
    buffer: list[str] = []
    buffer_first, buffer_tokens = line, 0
    for raw in text.splitlines(keepends=True):
        cost = _text_tokens(raw)
        if buffer and buffer_tokens + cost > _PIECE_TOKENS:
            spans.append((buffer_first, line - 1, "".join(buffer)))
            buffer, buffer_first, buffer_tokens = [], line, 0
        if cost > _PIECE_TOKENS:
            # At most 1.5 tokens per character (CJK or an escaped control character).
            width = _PIECE_TOKENS * 2 // 3
            spans.extend((line, line, raw[at : at + width]) for at in range(0, len(raw), width))
            buffer_first = line + 1
        else:
            buffer.append(raw)
            buffer_tokens += cost
        line += 1
    if buffer:
        spans.append((buffer_first, line - 1, "".join(buffer)))
    return [
        item
        | {"line_start": first, "line_end": last, "text": piece, "part": number}
        | {"parts": len(spans)}
        for number, (first, last, piece) in enumerate(spans, 1)
    ]


def query_history(
    conversations: Conversations,
    args: HistoryQuery,
    snapshots: Snapshots,
    owner: str,
) -> dict[str, object]:
    owners, scope, ids = _allowed(conversations, args)
    if args.refs is not None:
        items = _references(conversations, args, owners, scope)
        if measure(items)[1] <= DEFAULT_TOKENS:
            return {"items": items}
        # Never cut text: split oversized refs into consecutive pieces and page them.
        pieces = [piece for item in items for piece in _ref_pieces(item)]
        first, cursor = snapshots.page(owner, snapshots.put(owner, pieces))
        return {
            "items": first,
            **({"cursor": cursor, "cursor_lifetime": "process"} if cursor else {}),
        }
    sources = (
        source
        for source in chain.from_iterable(conversations.db.public_sources(key) for key in ids)
        if source.round is None or source.round >= args.since_round
    )
    if args.searching:
        hits = search_sources(
            sources,
            conversations.db.message_index,
            args.query,
            args.file_filter,
            regex=args.regex,
            limit=args.limit or 50,
        )
        found: dict[str, object] = {"items": hits}
        pages = pack(found, [Body(hit, "context") for hit in hits])
        if pages:
            found.update(cursor=snapshots.put(owner, pages), cursor_lifetime="process")
        return found
    artifacts = args.mode == "artifacts"
    items: list[dict[str, object]] = []
    for source in sources:
        index = conversations.db.message_index(*source[:3])
        if artifacts:
            key = source.message_id.split(":", 1)[0]
            cwd, facts, usage = conversations.db.artifact_context(key, source.message_id)
            if row := artifact_row(source, index, cwd, facts, usage):
                items.append(row)
        else:
            items.append(
                {
                    "message_id": source.message_id,
                    "kind": source.kind,
                    "status": source.status,
                    "round": source.round,
                    "delivered": "index",
                    **describe(index, source.message_id),
                }
            )
    if args.limit is not None:
        items = items[-args.limit :]
    if measure(items)[1] <= DEFAULT_TOKENS:
        return {"items": items}
    first, cursor = snapshots.page(owner, snapshots.put(owner, items))
    return {
        "items": first,
        **({"cursor": cursor, "cursor_lifetime": "process"} if cursor else {}),
    }


def pack_timeline(
    conversations: Conversations,
    data: dict[str, object],
    max_chars_per_item: int | None,
    snapshots: Snapshots,
    owner: str,
) -> dict[str, object]:
    rows = cast(list[dict[str, object]], data.get("tasks", data.get("messages", [])))
    bodies: list[Body] = []
    for row in rows:
        kind = row.get("kind")
        message_id = row.get("message_id")
        fields = ("output", "prompt") if data["kind"] == "task" else ("text",)
        for field in fields:
            value = row.get(field)
            if not isinstance(value, str):
                continue
            ref = (
                message_id
                if isinstance(message_id, str) and field != "prompt" and kind != "absent"
                else None
            )
            index = (
                conversations.db.message_index(ref, value, bool(row.get("capture_incomplete")))
                if ref and (len(value) > 4096 or max_chars_per_item is not None)
                else None
            )
            # A private/pending message has no usable transport reference. It can still be
            # folded for the same authorized caller, with the private timeline as its source.
            bodies.append(
                Body(
                    row,
                    field,
                    index,
                    kind == "pending_answer" or row.get("status") in ("failed", "blocked"),
                    ref,
                    metadata_prefix="prompt_" if field == "prompt" else "",
                )
            )
    token_limit = DEFAULT_TOKENS
    if max_chars_per_item is not None:
        token_limit = max(token_limit, max_chars_per_item * 3 // 2)
    if pages := pack(data, bodies, max_chars_per_item=max_chars_per_item, max_tokens=token_limit):
        data.update(cursor=snapshots.put(owner, pages), cursor_lifetime="process")
    return data
