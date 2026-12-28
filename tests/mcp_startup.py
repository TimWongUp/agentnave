"""Startup synchronization for tests of service-wide restart safety."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from unittest.mock import Mock, patch

import pytest
from mcp import Client

from agentnave import retention
from agentnave.mcp_server import mcp


@asynccontextmanager
async def client_after_startup() -> AsyncGenerator[Client]:
    """Wait only before the scenario so its own restart_safe transitions stay immediate."""
    with patch.object(retention, "cleanup", wraps=retention.cleanup) as cleanup:
        async with Client(mcp) as client:
            await _wait_for_startup(client, cleanup)
            yield client


async def _wait_for_startup(client: Client, cleanup: Mock) -> None:
    blockers: object = "no list_invocations reply"
    try:
        async with asyncio.timeout(5):
            while True:
                # The thread can still be unscheduled on connect. Observe entry into
                # cleanup (after _busy.set) *before* sampling restart_safe.
                started = cleanup.called
                result = await client.call_tool("list_invocations", {})
                assert not result.is_error and result.structured_content is not None
                listed = result.structured_content
                blockers = listed.get("blockers", [])
                if started and listed["restart_safe"] is True:
                    return
                await asyncio.sleep(0.01)
    except TimeoutError:
        pytest.fail(f"Startup timed out: cleanup_started={cleanup.called}, blockers={blockers}")
