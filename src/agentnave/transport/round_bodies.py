"""A published seat answer lives at its committed entry position."""

from __future__ import annotations

from agentnave.store import Conversation, EntryRecord, RoundRecord


def published_positions(entries: list[EntryRecord]) -> dict[tuple[int, str], int]:
    return {
        (entry.round, entry.seat): position
        for position, entry in enumerate(entries)
        if entry.kind == "answer" and entry.seat is not None
    }


def stored_round(round_: RoundRecord, positions: dict[tuple[int, str], int]) -> str:
    excluded = {
        index: {"output"}
        for index, seat in enumerate(round_.seats)
        if seat.committed and (round_.number, seat.seat_id) in positions
    }
    return (
        round_.model_dump_json(exclude={"seats": excluded})
        if excluded
        else round_.model_dump_json()
    )


def restore_round_bodies(state: Conversation) -> None:
    positions = published_positions(state.entries)
    for round_ in state.rounds:
        for seat in round_.seats:
            position = positions.get((round_.number, seat.seat_id))
            if seat.committed and seat.output is None and position is not None:
                seat.output = state.entries[position].text
