"""The worker sidecar's file channel keeps serving after a bad reply or an unreadable directory."""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.request
from pathlib import Path

import pytest

from agentnave.collab import sidecar as sidecar_module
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


@pytest.mark.asyncio
async def test_an_unreadable_channel_neither_stops_the_others_nor_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    claim = sidecar_module.claim_dropbox_requests
    sidecar = _sidecar(tmp_path, "ok")
    broken = True
    failures = 0

    def flaky(
        dropbox: Path, managed_parent: Path, *, max_bytes: int
    ) -> list[tuple[str, bytes | None, str | None]]:
        nonlocal failures
        if broken and dropbox == bad_dir:
            failures += 1
            raise OSError("directory unavailable")
        return claim(dropbox, managed_parent, max_bytes=max_bytes)

    try:
        bad = await _register(sidecar, "bad")  # Polled first.
        good = await _register(sidecar, "good")
        location = sidecar.binding_dropbox("bad")
        assert location is not None
        bad_dir = location[0]
        monkeypatch.setattr(sidecar_module, "claim_dropbox_requests", flaky)
        with caplog.at_level(logging.WARNING, logger=sidecar_module.__name__):
            assert (await _ask_by_file(sidecar, "good", good, "req-1"))["ok"] is True
            async with asyncio.timeout(5):
                while failures < 3:
                    await asyncio.sleep(0.02)
        # One warning for the whole outage, not one for each 0.2 s poll.
        assert [record.levelname for record in caplog.records] == ["WARNING"]
        broken = False
        assert (await _ask_by_file(sidecar, "bad", bad, "req-2"))["ok"] is True
        broken, failures = True, 0
        async with asyncio.timeout(5):
            while not failures:
                await asyncio.sleep(0.02)
    finally:
        await sidecar.close()
    assert sidecar.endpoint is None  # close() ran to its end: the local server is gone too.
