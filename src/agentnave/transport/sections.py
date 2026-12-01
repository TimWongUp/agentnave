"""Deterministic metadata for an exact, unmodified message body."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal, TypedDict

_HEAD = re.compile(r"^ {0,3}#{1,4}[ \t]+(.+?)\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FAILURE = re.compile(r"\b(?:Traceback|ERROR|FAILED|exit(?:ed)? (?:with )?code)\b", re.I)
_REF = re.compile(r"(?<![\w/])((?:[\w./\\-]+[/\\])?[\w.-]+\.[\w-]+):([1-9]\d*)")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U000323af]")
_CARD_LABELS = {
    "conclusion": r"conclusion|summary|结论",
    "artifacts": r"artifacts?|deliverables?|changes?|产物|改动(?:与产物)?|交付物",
    "unverified": r"unverified|未验证(?:项|范围)?",
    "blockers": r"blockers?|阻塞(?:项)?",
    "decisions": r"decisions?|待决定(?:事项)?",
}


class Section(TypedDict):
    section_id: str
    heading: str
    line_start: int
    line_end: int
    char_start: int
    char_end: int
    chars: int
    est_tokens: int
    refs: list[str]


@dataclass(frozen=True)
class MessageIndex:
    content_sha: str
    head_source: Literal["author", "derived"]
    card: dict[str, str]
    sections: list[Section]
    total_chars: int
    total_lines: int
    capture_incomplete: bool = False


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def estimate_tokens(text: str) -> int:
    cjk = len(_CJK.findall(text))
    return (cjk * 6 + len(text) - cjk + 3) // 4


def opening(text: str, limit: int) -> str:
    """Return an opening preview, preferring a nearby line or word boundary."""
    if len(text) <= limit:
        return text
    sample = text[:limit]
    floor = limit * 3 // 4
    newline = sample.rfind("\n", floor)
    if newline >= 0:
        return sample[: newline + 1]
    space = max(sample.rfind(separator, floor) for separator in (" ", "\t", "\r"))
    return sample[:space] if space >= 0 else sample


def _boundaries(lines: list[str]) -> list[tuple[int, str]]:
    boundaries = [(0, "Opening")]
    size = 0
    heading_seen = False
    fence: str | None = None
    in_error = False
    for pos, line in enumerate(lines):
        marker = _FENCE.match(line)
        if fence is not None:
            if (
                marker
                and marker[1][0] == fence[0]
                and len(marker[1]) >= len(fence)
                and not marker[2].strip()
            ):
                fence = None
            size += len(line)
            continue
        heading = _HEAD.match(line)
        failure = bool(_FAILURE.search(line))
        natural = pos > 0 and not lines[pos - 1].strip()
        if heading:
            title = heading[1].strip().rstrip("#").rstrip()
            heading_seen = True
        elif failure and not in_error:
            title = "Diagnostics"
        elif size >= 2800 and (natural or (not heading_seen and size >= 5600)) and not in_error:
            title = "Continuation"
        else:
            title = ""
        if title:
            if pos == boundaries[-1][0]:
                boundaries[-1] = (pos, title)
            else:
                boundaries.append((pos, title))
            size = 0
        if marker:
            fence = marker[1]
        if not line.strip() or heading:
            in_error = False
        elif failure:
            in_error = True
        size += len(line)
    return boundaries


def _sections(lines: list[str]) -> list[Section]:
    boundaries = _boundaries(lines)
    sections: list[Section] = []
    offset = 0
    for number, (first, title) in enumerate(boundaries, 1):
        last = boundaries[number][0] if number < len(boundaries) else len(lines)
        body = "".join(lines[first:last])
        sections.append(
            {
                "section_id": f"s{number}",
                "heading": opening(title, 200),
                "line_start": first + 1,
                "line_end": last,
                "char_start": offset,
                "char_end": offset + len(body),
                "chars": len(body),
                "est_tokens": estimate_tokens(body),
                "refs": list(dict.fromkeys(f"{path}:{line}" for path, line in _REF.findall(body))),
            }
        )
        offset += len(body)
    return sections


def _head(
    text: str, sections: list[Section]
) -> tuple[Literal["author", "derived"], dict[str, str]]:
    first = sections[0] if sections else None
    author = False
    body = text.lstrip()
    if first:
        candidate = text[: first["char_end"]].strip()
        heading = first["heading"].casefold()
        explicit = heading in {"交付头", "summary", "结论", "delivery summary"}
        compact = len(text) > 600 and len(sections) > 1 and 0 < len(candidate) <= 600
        if explicit or compact:
            author = True
            body = candidate
            if body.startswith("#"):
                _, _, body = body.partition("\n")
    card: dict[str, str] = {}
    if author:
        for line in body.splitlines():
            clean = line.lstrip(" -*")
            for key, label in _CARD_LABELS.items():
                match = re.match(rf"(?:{label})\**\s*[:：]\s*(.*)", clean, re.I)
                if match and match[1].strip():
                    card[key] = opening(match[1].strip(), 600)
                    break
    else:
        for line in body.splitlines():
            if _FAILURE.search(line) or re.match(r"\s*(?:blocker|阻塞)\b", line, re.I):
                card["blockers"] = opening(line.strip(), 300)
                break
    paragraph = re.split(r"\n\s*\n", body.strip(), maxsplit=1)[0]
    if paragraph and "conclusion" not in card:
        card["conclusion"] = opening(paragraph, 600)
    return ("author" if author else "derived"), card


def index_message(text: str, capture_incomplete: bool = False) -> MessageIndex:
    lines = text.splitlines(keepends=True)
    sections = _sections(lines) if lines else []
    source, card = _head(text, sections)
    return MessageIndex(
        fingerprint(text), source, card, sections, len(text), len(lines), capture_incomplete
    )
