"""Deterministic metadata for an exact, unmodified message body."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from itertools import chain
from typing import Literal, TypedDict

_HEAD = re.compile(r"^ {0,3}#{1,4}[ \t]+(.+?)\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FAILURE = re.compile(r"\b(?:Traceback|ERROR|FAILED|exit(?:ed)? (?:with )?code)\b", re.I)
_PATH_RUN = re.compile(r"[\w./\\-]+")
_PATH_START = re.compile(r"(?<![\w/])[\w./\\-]")
_LINE_NUMBER = re.compile(r":[1-9]\d*")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U000323af]")
_DELIVERY_HEADINGS = {"交付头", "summary", "结论", "delivery summary"}
_MEMORY_LINE = re.compile(r"(?:记忆|memory)\s*((?:\[[^\[\]]*\]\s*)*)[:：]\s*(.*)", re.I)
_MEMORY_TAG = re.compile(r"\[([^\[\]]*)\]\s*")
_BULLET = re.compile(r"\s*[-*]\s+(.*)")
_MEMORY_TIERS: dict[str, Literal["profile", "log"]] = {
    "档案": "profile",
    "profile": "profile",
    "日志": "log",
    "log": "log",
}
_MEMORY_ACTIONS: dict[str, Literal["write", "forget"]] = {
    "忘记": "forget",
    "forget": "forget",
    "写入": "write",
    "write": "write",
}
_CARD_LABELS = {
    "conclusion": r"conclusion|summary|结论",
    "artifacts": r"artifacts?|deliverables?|changes?|产物|改动(?:与产物)?|交付物",
    "unverified": r"unverified|未验证(?:项|范围)?",
    "blockers": r"blockers?|阻塞(?:项)?",
    "decisions": r"decisions?|待决定(?:事项)?",
}


class SectionLocation(TypedDict):
    section_id: str
    heading: str
    line_start: int
    line_end: int


class Section(SectionLocation):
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


@dataclass(frozen=True)
class MemoryProposal:
    tier: Literal["profile", "log"]
    action: Literal["write", "forget"]
    text: str


def _memory_proposal(body: str, tags: list[str]) -> MemoryProposal | None:
    tier: Literal["profile", "log"] = "log"
    action: Literal["write", "forget"] = "write"
    seen: set[str] = set()
    for label in tags:
        tag = label.strip().casefold()
        if tag in _MEMORY_TIERS and "tier" not in seen:
            tier = _MEMORY_TIERS[tag]
            seen.add("tier")
        elif tag in _MEMORY_ACTIONS and "action" not in seen:
            action = _MEMORY_ACTIONS[tag]
            seen.add("action")
        else:
            return None
    return MemoryProposal(tier, action, body.strip()) if body.strip() else None


def _heading_title(heading: re.Match[str]) -> str:
    return heading[1].strip().rstrip("#").rstrip()


def _heading_depth(line: str) -> int:
    heading = line.lstrip(" ")
    return len(heading) - len(heading.lstrip("#"))


def _closes_fence(marker: re.Match[str] | None, fence: str) -> bool:
    return bool(marker and marker[1].startswith(fence) and not marker[2].strip())


def extract_memory_proposals(text: str) -> list[MemoryProposal]:
    """Read proposals from the original delivery heading or opening paragraph."""
    lines = iter(text.lstrip("\r\n").splitlines())
    while (first := next(lines, None)) is not None and not first.strip():
        pass
    if first is None:
        return []
    opening_heading = _HEAD.match(first)
    explicit = bool(
        opening_heading and _heading_title(opening_heading).casefold() in _DELIVERY_HEADINGS
    )
    source = lines if explicit else chain((first,), lines)
    proposals: list[MemoryProposal] = []
    block_tags: list[str] | None = None
    fence: str | None = None
    paragraph_ended = False
    for line in source:
        marker = _FENCE.match(line)
        if fence is not None:
            if _closes_fence(marker, fence):
                fence = None
            continue
        bullet = _BULLET.fullmatch(line)
        if paragraph_ended and not (block_tags is not None and (bullet or not line.strip())):
            break
        if marker:
            block_tags = None
            fence = marker[1]
            continue
        if not line.strip():
            paragraph_ended = not explicit
            continue
        if heading := _HEAD.match(line):
            if _heading_title(heading).casefold() not in {"记忆", "memory"}:
                break
            if explicit and _heading_depth(line) <= _heading_depth(first):
                break
            block_tags = []
            continue
        body = (bullet[1] if bullet else line).strip()
        if match := _MEMORY_LINE.fullmatch(body):
            tags = _MEMORY_TAG.findall(match[1])
            body = match[2]
            block_tags = tags if not body.strip() else None
        elif bullet and block_tags is not None:
            tags = block_tags.copy()
            while label := _MEMORY_TAG.match(body):
                tags.append(label[1])
                body = body[label.end() :]
            body = body.lstrip(":：").strip()
        else:
            block_tags = None
            continue
        if proposal := _memory_proposal(body, tags):
            proposals.append(proposal)
    return proposals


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


def _card_label_value(line: str, label: str) -> str | None:
    match = re.match(rf"(?:{label})\**\s*[:：]\s*(.*)", line.lstrip(" -*"), re.I)
    return match[1].strip() if match and match[1].strip() else None


def wait_summary(text: str) -> tuple[Literal["author", "derived"], str]:
    """Extract a wait-only excerpt without changing the frozen index's card or source."""
    lines = iter(text.splitlines())
    first = next((line for line in lines if line.strip()), "")
    heading = _HEAD.match(first)
    author = bool(heading and _heading_title(heading).casefold() in _DELIVERY_HEADINGS)
    depth = _heading_depth(first) if author else 0
    body = [] if heading else [first]
    marker = _FENCE.match(first)
    fence = marker[1] if marker else None
    for line in lines:
        if not author and body and not line.strip():
            break
        marker = _FENCE.match(line)
        if fence is not None:
            if _closes_fence(marker, fence):
                fence = None
        elif marker:
            fence = marker[1]
        elif _HEAD.match(line) and (not author or _heading_depth(line) <= depth):
            break
        if body or line.strip():
            body.append(line)
    summary = "\n".join(body).strip()
    if author and "\n" not in summary:
        # Keep the existing conclusion value for a single labeled line.
        summary = _card_label_value(summary, _CARD_LABELS["conclusion"]) or summary
    limit = 1200
    if len(summary) > limit:
        summary = opening(summary, limit - 1).rstrip() + "…"
    return ("author" if author else "derived"), summary


def _boundaries(lines: list[str]) -> list[tuple[int, str]]:
    boundaries = [(0, "Opening")]
    size = 0
    heading_seen = False
    fence: str | None = None
    in_error = False
    for pos, line in enumerate(lines):
        marker = _FENCE.match(line)
        if fence is not None:
            if _closes_fence(marker, fence):
                fence = None
            size += len(line)
            continue
        heading = _HEAD.match(line)
        failure = bool(_FAILURE.search(line))
        natural = pos > 0 and not lines[pos - 1].strip()
        if heading:
            title = _heading_title(heading)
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


def _refs(text: str) -> list[str]:
    r"""Each distinct `path/name.ext:line`, in order.

    `(?<![\w/])((?:[\w./\\-]+[/\\])?[\w.-]+\.[\w-]+):([1-9]\d*)` finds the same ones, but starts
    over at every backslash of a long run and takes quadratic time. A path always ends where its
    run of path characters does, so each run is read once instead.
    """
    refs: dict[str, None] = {}
    pos = 0
    while run := _PATH_RUN.search(text, pos):
        begin, pos = run.span()
        number = _LINE_NUMBER.match(text, pos)
        if number is None:
            continue
        name = max(text.rfind("/", begin, pos), text.rfind("\\", begin, pos)) + 1
        dot = text.rfind(".", begin, pos)
        if not name < dot < pos - 1:
            continue
        start = _PATH_START.search(text, begin, dot)
        if start is not None and start.start() == name - 1:
            # Nothing before the last separator can start the path, so only the name is left.
            start = _PATH_START.search(text, name, dot)
        if start is not None:
            pos = number.end()
            refs[text[start.start() : pos]] = None
    return list(refs)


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
                "refs": _refs(body),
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
        explicit = heading in _DELIVERY_HEADINGS
        compact = len(text) > 600 and len(sections) > 1 and 0 < len(candidate) <= 600
        if explicit or compact:
            author = True
            body = candidate
            if body.startswith("#"):
                _, _, body = body.partition("\n")
    card: dict[str, str] = {}
    if author:
        for line in body.splitlines():
            for key, label in _CARD_LABELS.items():
                if value := _card_label_value(line, label):
                    card[key] = opening(value, 600)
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
