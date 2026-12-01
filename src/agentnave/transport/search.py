"""Literal and regular-expression search over explicitly supplied public sources."""

from __future__ import annotations

import fnmatch
import re
import time
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from itertools import accumulate

from agentnave.transport.history import Source
from agentnave.transport.sections import MessageIndex

_SEARCH_DEADLINE_SECONDS = 2.0


def _path_matches(refs: list[str], file_filter: str | None) -> bool:
    if not file_filter:
        return True
    match = file_filter.casefold()
    return any(
        match in path or fnmatch.fnmatchcase(path, match)
        for ref in refs
        if (path := ref.rsplit(":", 1)[0].casefold())
    )


def _hits(
    source: Source,
    index: MessageIndex,
    offsets: Iterable[int],
    file_filter: str | None,
) -> Iterator[dict[str, object]]:
    lines = source.text.splitlines(keepends=True)
    ends = list(accumulate(map(len, lines)))
    sections = index.sections
    section_ends = [section["char_end"] for section in sections]
    seen: set[int] = set()
    for offset in offsets:
        position = min(bisect_right(section_ends, offset), len(sections) - 1)
        section = sections[position]
        if not _path_matches(section["refs"], file_filter):
            continue
        line = min(bisect_right(ends, offset) + 1, len(lines))
        if line in seen:
            continue
        seen.add(line)
        left, right = max(1, line - 3), min(len(lines), line + 3)
        yield {
            "message_id": source.message_id,
            "section_id": section["section_id"],
            "ref": f"{source.message_id}#{section['section_id']}@{index.content_sha[:8]}",
            "line": line,
            "context_start": left,
            "context_end": right,
            "context": "".join(lines[left - 1 : right]),
        }


def search_sources(
    sources: Iterable[Source],
    index_for: Callable[[str, str, bool], MessageIndex],
    query: str | None,
    file_filter: str | None,
    *,
    regex: bool,
    limit: int,
    deadline_seconds: float = _SEARCH_DEADLINE_SECONDS,
) -> list[dict[str, object]]:
    pattern = re.compile(query if regex else re.escape(query), re.I) if query else None
    deadline = time.monotonic() + deadline_seconds
    hits: list[dict[str, object]] = []
    for source in sources:
        if time.monotonic() > deadline:
            raise ValueError("Search timed out; narrow the query, regex, or scope.")
        if not source.text:
            continue
        if pattern is not None and not pattern.search(source.text):
            continue
        index = index_for(source.message_id, source.text, source.capture_incomplete)
        offsets = (
            (match.start() for match in pattern.finditer(source.text))
            if pattern
            else (section["char_start"] for section in index.sections)
        )
        for hit in _hits(source, index, offsets, file_filter):
            hits.append(hit)
            if len(hits) >= limit:
                return hits
            if time.monotonic() > deadline:
                raise ValueError("Search timed out; narrow the query, regex, or scope.")
    return hits
