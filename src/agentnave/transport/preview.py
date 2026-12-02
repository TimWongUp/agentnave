"""Opening previews for the tray, with explicit locators into the same database."""

from collections.abc import Iterator
from typing import cast

from agentnave.transport.sections import opening

PREVIEW_CHARS = 4096


def _rows(value: object) -> Iterator[dict[str, object]]:
    if isinstance(value, list):
        yield from cast(list[dict[str, object]], value)


def _preview(
    row: dict[str, object], field: str, locator: dict[str, object], *, message: bool = False
) -> None:
    text = row.get(field)
    if not isinstance(text, str) or len(text) <= PREVIEW_CHARS:
        return
    row[field] = opening(text, PREVIEW_CHARS)
    if message:
        row.update(truncated=True, full_chars=len(text), body_locator=locator)
    else:
        row.update(
            {
                f"{field}_truncated": True,
                f"{field}_chars": len(text),
                f"{field}_locator": locator,
            }
        )


def slim_director(
    director: dict[str, object], published: dict[tuple[int, str], int]
) -> dict[str, object]:
    for task in _rows(director.get("tasks")):
        for field in ("output", "prompt"):
            _preview(task, field, {"kind": "task", "task_id": task["id"], "field": field})
    for position, message in enumerate(_rows(director.get("messages"))):
        _preview(message, "text", {"kind": "entry", "position": position}, message=True)
    for collection, field in (("private_messages", "output"), ("instructions", "instruction")):
        for message in _rows(director.get(collection)):
            _preview(
                message,
                "text",
                {
                    "kind": "seat",
                    "round": message["round"],
                    "seat_id": message["seat_id"],
                    "field": field,
                },
                message=True,
            )
    latest = director.get("round")
    if isinstance(latest, dict):
        latest = cast(dict[str, object], latest)
        for seat in _rows(latest.get("seats")):
            for field in ("output", "instruction"):
                number, seat_id = latest["number"], seat["seat_id"]
                assert isinstance(number, int) and isinstance(seat_id, str)
                position = published.get((number, seat_id)) if field == "output" else None
                locator: dict[str, object] = (
                    {"kind": "entry", "position": position}
                    if position is not None
                    else {"kind": "seat", "round": number, "seat_id": seat_id, "field": field}
                )
                _preview(seat, field, locator)
    return director
