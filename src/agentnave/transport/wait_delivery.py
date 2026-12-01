"""Pack wait bodies before updating the once-per-round delivery markers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from agentnave.mcp_payloads import WaitPayload
from agentnave.transport.packer import DEFAULT_TOKENS, Body, Detail, pack

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.group import Round


@dataclass(frozen=True)
class WaitDelivery:
    detail: Detail = "auto"
    max_chars: int | None = None


DEFAULT_WAIT_DELIVERY = WaitDelivery()


def budget_wait(
    payload: WaitPayload,
    rounds: list[Round],
    conversations: Conversations,
    delivery: WaitDelivery,
) -> list[dict[str, object]]:
    bodies: list[Body] = []
    for update in payload["updates"]:
        if (output := update.get("output")) and update["status"] != "running":
            row = cast(dict[str, object], update)
            reference = update.get("message_id")
            index = None
            if reference and (len(output) > 4096 or delivery.detail != "auto"):
                index = conversations.db.message_index(
                    reference, output, update.get("capture_incomplete", False)
                )
            bodies.append(
                Body(
                    row,
                    "output",
                    index,
                    update["status"] != "succeeded",
                    reference,
                    mark_full=len(output) > 4096,
                )
            )
    for found in payload["rounds"]:
        refs = {
            entry.get("seat"): entry["message_id"]
            for entry in found["entries"]
            if entry["kind"] == "answer"
        }
        for seat in found["seats"]:
            if (output := seat.get("output")) and seat["status"] != "running":
                row = cast(dict[str, object], seat)
                reference = refs.get(seat["seat_id"])
                if reference and (len(output) > 4096 or delivery.detail != "auto"):
                    index = conversations.db.message_index(
                        reference, output, seat.get("capture_incomplete", False)
                    )
                else:
                    index = None
                if reference and (len(output) > 4096 or delivery.detail != "auto"):
                    seat["message_id"] = reference
                bodies.append(
                    Body(
                        row,
                        "output",
                        index,
                        seat["status"] != "succeeded",
                        reference,
                        mark_full=len(output) > 4096,
                    )
                )
    token_limit = DEFAULT_TOKENS
    if delivery.detail == "full" and delivery.max_chars is not None:
        token_limit = max(token_limit, delivery.max_chars * 3 // 2)
    pages = pack(
        payload,
        bodies,
        detail=delivery.detail,
        max_chars=delivery.max_chars,
        max_tokens=token_limit,
    )
    for found, round_ in zip(payload["rounds"], rounds, strict=True):
        for seat, run in zip(found["seats"], round_.runs, strict=True):
            if seat.get("output") and run.result is not None:
                run.output_returned = True
        round_.release_delivered_outputs()
    return pages
