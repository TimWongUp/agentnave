"""Plan a forwarded excerpt before writing it to a managed destination."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from agentnave.transport.packer import Body, describe, pack
from agentnave.transport.references import ForwardMode, ForwardSliceSpec, parse_reference, select
from agentnave.transport.sections import MessageIndex


@dataclass(frozen=True, slots=True)
class Forwarded:
    message_id: str
    text: str
    source: str
    capture_incomplete: bool = False
    max_chars: int | None = None
    index: MessageIndex | None = None


def slice_forward(item: Forwarded, value: str | ForwardSliceSpec, index: MessageIndex) -> Forwarded:
    spec = ForwardSliceSpec(message_id=value) if isinstance(value, str) else value
    ref = parse_reference(spec.message_id)
    selected = select(item.text, index, ref, spec)
    if spec.view in ("card", "sections") and not (ref.anchor or spec.sections or spec.line_range):
        row = describe(index, item.message_id)
        if spec.view == "card":
            row.pop("toc")
            row.pop("omitted_sections")
        else:
            row.pop("card")
        selected = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
    return replace(
        item,
        message_id=spec.message_id,
        text=selected,
        max_chars=spec.max_chars,
        index=index if selected == item.text else None,
    )


def plan_forwards(
    messages: list[Forwarded], mode: ForwardMode
) -> tuple[list[Forwarded], list[tuple[str, str]]]:
    rows: list[dict[str, object]] = [
        {"text": item.text, "message_id": item.message_id, "source": item.source}
        for item in messages
    ]
    attach: list[tuple[str, str]] = []
    bodies: list[Body] = []
    for item, row in zip(messages, rows, strict=True):
        if item.capture_incomplete:
            row["capture_incomplete"] = True
        ref = parse_reference(item.message_id)
        # Section ids for a synthetic excerpt are local to it, not the original message.
        reference = (
            ref.message_id if ("#" not in item.message_id and item.index is not None) else None
        )
        bodies.append(
            Body(
                row,
                "text",
                index=item.index,
                reference=reference,
                detail="card" if mode == "attach" else None,
                max_chars=item.max_chars,
            )
        )
    pack(rows, bodies, max_tokens=6000)
    rendered: list[Forwarded] = []
    for item, row in zip(messages, rows, strict=True):
        if isinstance(row.get("text"), str):
            rendered.append(item)
            continue
        attach.append((item.message_id, item.text))
        fields = {key: value for key, value in row.items() if key not in ("source", "message_id")}
        rendered.append(
            replace(item, text=json.dumps(fields, ensure_ascii=False, separators=(",", ":")))
        )
    return rendered, attach
