"""Shared Markdown and credential rules for memory readers and writers."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from agentnave.native_prompts import MASK, mask_secrets


def frontmatter_line_count(text: str) -> int:
    lines = text.removeprefix("\ufeff").splitlines()
    if lines and lines[0].rstrip() == "---":
        for index, line in enumerate(lines[1:], 2):
            if line.rstrip() in ("---", "..."):
                return index
    return 0


def is_page_disabled(text: str) -> bool:
    end = frontmatter_line_count(text)
    return bool(end) and any(
        line.rstrip() == "disabled: true" for line in text.splitlines()[1 : end - 1]
    )


def strip_frontmatter(text: str) -> str:
    end = frontmatter_line_count(text)
    return "".join(text.splitlines(keepends=True)[end:]) if end else text.removeprefix("\ufeff")


def is_resident_page(name: str) -> bool:
    return name.isascii() and name.lower() in ("profile.md", "preferences.md")


def detect_eol(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def join_preserving_eol(lines: Sequence[str], before: str) -> str:
    eol = detect_eol(before)
    return eol.join(lines) + (eol if lines and (not before or before.endswith("\n")) else "")


def is_valid_subpage_slug(slug: str) -> bool:
    # The existing lowercase slug grammar also excludes drives, extensions and separators.
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug)) and not re.fullmatch(
        r"con|prn|aux|nul|(?:com|lpt)[1-9]", slug
    )


def description_line(description: str) -> str:
    # JSON double-quoted scalars are valid YAML, including escaped quotes and controls.
    return "description: " + json.dumps(description, ensure_ascii=False)


_EXPLICIT_SECRET = re.compile(
    r"(?:password|passwd|api[_-]?key|access[_-]?token|secret|密码|口令|验证码)[\"']?\s*[:=：]\s*"
    r"(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;]+)"
    r"|(?<![A-Za-z0-9_-])(?:sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{8,}"
    r"|(?<![A-Za-z0-9_-])AKIA[0-9A-Z]{16}(?![A-Za-z0-9_-])"
    r"|(?<![A-Za-z0-9_-])xox[abprs]-[a-z0-9-]{10,}"
    r"|(?<![A-Za-z0-9_-])Bearer\s+[a-z0-9._~+/=-]{8,}"
    r"|eyJ[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+",
    re.I,
)
_CARD = re.compile(
    r"(?P<sha>(?<![a-fA-F0-9])[a-fA-F0-9]{40}(?![a-fA-F0-9]))|(?<!\d)(?:[0-9][ -]?){12,18}[0-9](?!\d)"
)
_OPAQUE = re.compile(
    r"(?<![A-Za-z0-9_/-])[A-Fa-f0-9]{41,}(?![A-Za-z0-9_/-])"
    r"|(?<![A-Za-z0-9_+/-])[A-Za-z0-9+/]{48,}={0,2}(?![A-Za-z0-9_+/-])"
    r"|(?<![A-Za-z0-9_+/-])[A-Za-z0-9_-]{48,}={0,2}(?![A-Za-z0-9_+/-])"
)


def _luhn(card: str) -> bool:
    digits = [int(char) for char in reversed(card) if char.isascii() and char.isdigit()]
    doubled = (digit * (1 + (index % 2)) for index, digit in enumerate(digits))
    return sum(digit - 9 if digit > 9 else digit for digit in doubled) % 10 == 0


def _is_high_entropy_segment(part: str) -> bool:
    return (
        len(part) >= 10
        and any(c.isascii() and c.isupper() for c in part)
        and any(c.isascii() and c.islower() for c in part)
        and any(c.isascii() and c.isdigit() for c in part)
    )


def _is_likely_path(text: str, start: int, end: int, token: str) -> bool:
    if "/" not in token or "+" in token or token.endswith("="):
        return False
    has_path_context = (
        token.startswith("/")
        or (start >= 1 and text[start - 1] == "/")
        or (
            start >= 2
            and text[start - 2].isascii()
            and text[start - 2].isalpha()
            and text[start - 1] == ":"
        )
        or (end < len(text) and text[end] in "./-_")
    )
    if not has_path_context:
        return False
    parts = [part for part in token.split("/") if part]
    if len(parts) < 2:
        return False
    return not any(len(part) >= 24 or _is_high_entropy_segment(part) for part in parts)


def _mask_opaque(text: str, match: re.Match[str]) -> str:
    token = match[0]
    if _is_likely_path(text, match.start(), match.end(), token):
        return token
    if "_" in token or "-" in token:
        return MASK if _is_high_entropy_segment(token) and len(set(token)) >= 16 else token
    return MASK if len(set(token)) >= 10 or re.fullmatch(r"[a-fA-F0-9]+", token) else token


def sanitize_memory_text(text: str) -> tuple[str, bool]:
    """Keep native environment/ephemeral secret masking and add memory-specific checks."""
    cleaned = _EXPLICIT_SECRET.sub(MASK, mask_secrets(text))
    cleaned = _OPAQUE.sub(lambda match: _mask_opaque(cleaned, match), cleaned)
    cleaned = _CARD.sub(
        lambda match: MASK if not match["sha"] and _luhn(match[0]) else match[0], cleaned
    )
    return cleaned, cleaned != text
