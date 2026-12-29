"""A seat choice whose account is full when the new thread takes its slot (ADR-0127).

Choosing skips full accounts from a snapshot, and another server may take the last slot before
this one does; a thread the seat chose then chooses again. A CLI or account the caller named,
and a resumed session, are never switched.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal

from mcp.server.mcpserver.exceptions import ToolError

from agentnave.account_limits import AccountCapacityError
from agentnave.host import Host
from agentnave.members import role_seat
from agentnave.seat_fallbacks import specialist_fallback_seat


def selectable_choices(
    seat_name: str,
    host: Host,
    *,
    explicit: bool,
    access: Literal["read", "write"] | None = None,
    sub_boss: bool = False,
) -> int:
    """How many configured choices a start may go through; 1 when nothing may be switched."""
    if explicit or not seat_name:
        return 1
    configured = role_seat(seat_name, host)
    if not configured:
        return 1
    total = 1 + len(configured.fallbacks)
    if group_fb := specialist_fallback_seat(seat_name, host, access, sub_boss=sub_boss):
        total += 1 + len(group_fb[1].fallbacks)
    return total


async def with_reselection[T](start: Callable[[], Awaitable[T]], choices: int) -> T:
    """Run start, which selects from a fresh snapshot each time, until a slot is taken, at
    most once per configured choice."""
    attempt = 1
    while True:
        try:
            return await start()
        except AccountCapacityError as exc:
            if attempt >= choices:
                exhausted = ". No other choice of this seat is available." if choices > 1 else ""
                raise ToolError(f"{exc}{exhausted}") from exc
            attempt += 1
