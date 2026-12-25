"""The worker sidecar's file channel keeps serving after a bad reply."""

from __future__ import annotations

import asyncio
import json
import urllib.request
from pathlib import Path

import pytest

from agentnave.collab.mail_db import MailDB
from agentnave.collab.sidecar import ENV_AUTH, WorkerSidecar

_FETCH: dict[str, object] = {"action": "fetch-ref", "ref": "c1:t:1"}


def _sidecar(root: Path, text: str) -> WorkerSidecar:
    return WorkerSidecar(MailDB(root), data_root=root, fetch_ref=lambda _b, _r, _a: {"text": text})


async def _register(sidecar: WorkerSidecar, worker: str) -> str:
    env = await sidecar.register(
        invocation_id=worker,
        workspace_id="ws",
        conversation_id="c",
        authorized_refs=frozenset({"c1:t:1"}),
    )
    return env[ENV_AUTH]


async def _ask_by_file(
    sidecar: WorkerSidecar, worker: str, token: str, req_id: str, wait: float = 5
) -> dict[str, object]:
    location = sidecar.binding_dropbox(worker)
    assert location is not None
    envelope = {"invocation_id": worker, "token": token, "payload": _FETCH}
    (location[0] / "inbox" / f"{req_id}.json").write_text(json.dumps(envelope), encoding="utf-8")
    reply = location[0] / "outbox" / f"{req_id}.json"
    async with asyncio.timeout(wait):
        while not reply.exists():
            await asyncio.sleep(0.02)
    return json.loads(reply.read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_half_an_emoji_still_reaches_the_worker_by_http_and_by_file(tmp_path: Path) -> None:
    sidecar = _sidecar(tmp_path, "cut \ud83d end")
    try:
        token = await _register(sidecar, "worker")
        request = urllib.request.Request(
            str(sidecar.endpoint),
            data=json.dumps(_FETCH).encode(),
            headers={"Authorization": f"Bearer {token}"},
        )

        def post() -> dict[str, object]:
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))

        expected = {"ok": True, "item": {"text": "cut \ufffd end"}}
        assert await asyncio.to_thread(post) == expected
        assert await _ask_by_file(sidecar, "worker", token, "req-1") == expected
    finally:
        await sidecar.close()
