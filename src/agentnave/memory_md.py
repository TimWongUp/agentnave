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
    r"|(?:sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{8,}|AKIA[0-9A-Z]{16}"
    r"|xox[abprs]-[a-z0-9-]{10,}|Bearer\s+[a-z0-9._~+/=-]+"
    r"|eyJ[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+",
    re.I,
)
_CARD = re.compile(
    r"(?P<sha>(?<![a-fA-F0-9])[a-fA-F0-9]{40}(?![a-fA-F0-9]))|(?<!\d)(?:[0-9][ -]?){12,18}[0-9](?!\d)"
)
_OPAQUE = re.compile(r"[A-Fa-f0-9]{41,}|[A-Za-z0-9_+-]{48,}={0,2}")
# Base64 can itself contain '/'. Inspect slash-bearing tokens separately from paths.
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+][A-Za-z0-9+/]{47,}={0,2}")


def _luhn(card: str) -> bool:
    digits = [int(char) for char in reversed(card) if char.isascii() and char.isdigit()]
    doubled = (digit * (1 + (index % 2)) for index, digit in enumerate(digits))
    return sum(digit - 9 if digit > 9 else digit for digit in doubled) % 10 == 0


def _mask_opaque(match: re.Match[str]) -> str:
    token = match[0]
    if "/" in token and not (
        token.endswith("=") or "+" in token or any(len(part) >= 24 for part in token.split("/"))
    ):
        return token
    return MASK if len(set(token)) >= 10 or re.fullmatch(r"[a-fA-F0-9]+", token) else token


def sanitize_memory_text(text: str) -> tuple[str, bool]:
    """Keep native environment/ephemeral secret masking and add memory-specific checks."""
    cleaned = _EXPLICIT_SECRET.sub(MASK, mask_secrets(text))
    cleaned = _OPAQUE.sub(_mask_opaque, _BASE64.sub(_mask_opaque, cleaned))
    cleaned = _CARD.sub(
        lambda match: MASK if not match["sha"] and _luhn(match[0]) else match[0], cleaned
    )
    return cleaned, cleaned != text
