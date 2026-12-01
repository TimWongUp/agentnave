"""Message references and explicit forward slices."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentnave.transport.sections import MessageIndex

_REFERENCE = re.compile(
    r"([^:#@]+:[te]:[^:#@]+)(?:#(s[1-9]\d*|L[1-9]\d*(?:-[1-9]\d*)?))?"
    r"(?:@([a-fA-F0-9]{8}))?\Z"
)
type ForwardMode = Literal["auto", "inline", "attach"]


class ForwardSliceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str
    view: Literal["auto", "full", "card", "sections"] = "auto"
    sections: list[str] | None = Field(default=None, max_length=100)
    line_range: tuple[int, int] | None = None
    max_chars: int | None = Field(default=None, ge=1)


type ForwardSpecs = list[str | ForwardSliceSpec]


@dataclass(frozen=True)
class Reference:
    message_id: str
    anchor: str | None = None
    sha: str | None = None

    @property
    def conversation_id(self) -> str:
        return self.message_id.split(":", 1)[0]


def parse_reference(value: str) -> Reference:
    if match := _REFERENCE.fullmatch(value):
        return Reference(match[1], match[2], match[3].lower() if match[3] else None)
    raise ValueError(f"{value} is not a workspace message id or section reference")


def check_version(ref: Reference, index: MessageIndex) -> None:
    if ref.sha and not index.content_sha.startswith(ref.sha):
        raise ValueError(
            f"Version mismatch for {ref.message_id}: current fingerprint is {index.content_sha[:8]}"
        )


def _line_slice(body: str, first: int, last: int) -> tuple[int, int, str]:
    lines = body.splitlines(keepends=True)
    if not 1 <= first <= last <= len(lines):
        raise ValueError(f"Line range L{first}-{last} is outside this message")
    return first, last, "".join(lines[first - 1 : last])


def extract(
    body: str,
    index: MessageIndex,
    anchor: str | None,
) -> tuple[int, int, str]:
    if anchor is None:
        return (1 if index.total_lines else 0), index.total_lines, body
    if anchor.startswith("L"):
        first, _, last = anchor[1:].partition("-")
        return _line_slice(body, int(first), int(last or first))
    for section in index.sections:
        if section["section_id"] == anchor:
            return (
                section["line_start"],
                section["line_end"],
                body[section["char_start"] : section["char_end"]],
            )
    raise ValueError(f"Unknown section {anchor}")


def select(body: str, index: MessageIndex, ref: Reference, spec: ForwardSliceSpec) -> str:
    check_version(ref, index)
    if sum(bool(value) for value in (ref.anchor, spec.sections, spec.line_range)) > 1:
        raise ValueError("Use just one of a reference anchor, sections, or line_range")
    if spec.view in ("full", "card") and (spec.sections or spec.line_range):
        raise ValueError(f"Forward view {spec.view} cannot be combined with sections or line_range")
    if spec.sections:
        return "\n\n".join(
            extract(body, index, anchor)[2] for anchor in dict.fromkeys(spec.sections)
        )
    if spec.line_range:
        return _line_slice(body, *spec.line_range)[2]
    return extract(body, index, ref.anchor)[2]
