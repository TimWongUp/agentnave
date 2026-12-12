"""Isolated STDIO server for dispatch_evals. Only a local test double can run here."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4


def seed(root: Path, count: int) -> None:
    from agentnave.db import Database
    from agentnave.store import Conversation, TaskRecord, now

    db = Database(root)
    try:
        for i in range(count):
            key = f"history-{i:08}"
            task = TaskRecord(
                id=key,
                provider="codebuddy",
                model="fixture",
                cwd=str(root),
                prompt="ok",
                time=now(),
                session_id=key,
                status="succeeded",
                output="ok",
            )
            db.save(None, Conversation(id=key, title=key, kind="task", tasks=[task]), None)
    finally:
        db.close()


def record(path: Path, **data: Any) -> None:
    with path.open("a", encoding="utf-8") as stream:
        print(json.dumps(data), file=stream)


def worker(root: Path) -> None:
    frame = json.loads(sys.stdin.buffer.readline())
    prompt = frame["message"]["content"][0]["text"]
    token = (root / "challenge").read_text()
    resume = next((a[9:] for a in sys.argv if a.startswith("--resume=")), None)
    state = root / "session"
    if resume is None:
        sid = str(uuid4())
        state.write_text(sid)
    else:
        sid = state.read_text()
        if resume != sid:
            raise ValueError("wrong session")
    record(
        root / "workers",
        ready_ns=time.perf_counter_ns(),
        resume=bool(resume),
        prompt_bytes=len(prompt.encode()),
        attachment="INDEX.md" in prompt,
    )
    print(
        json.dumps(
            dict(
                type="result",
                result=token if resume else "READY",
                session_id=sid,
                num_turns=1,
                is_error=False,
            )
        ),
        flush=True,
    )


def serve(root: Path) -> None:
    for key in list(os.environ):
        if key.startswith(("AGENTNAVE_", "T3CODE_")):
            del os.environ[key]
    data = root / "data"
    os.environ.update(
        AGENTNAVE_DATA_DIR=str(data), AGENTNAVE_HOST="pi", AGENTNAVE_HOST_SESSION_ID="dispatch-eval"
    )
    from unittest.mock import patch

    from agentnave import mcp_dispatch
    from agentnave.adapters.codebuddy import CodeBuddyAdapter
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager
    from agentnave.mcp_server import _Server, main

    original, listing, scan = _Server.call_tool, _Server.list_tools, Conversations.scan
    wait_to_spawn = InvocationManager._wait_to_spawn
    choose = mcp_dispatch.choose_auto_seat
    seat_ns = 0
    scans = 0
    scan_ns = 0

    async def timed_seat(*args, **kwargs):
        nonlocal seat_ns
        start = time.perf_counter_ns()
        try:
            return await choose(*args, **kwargs)
        finally:
            seat_ns += time.perf_counter_ns() - start

    async def timed_spawn(manager, invocation):
        start = time.perf_counter_ns()
        ready = await wait_to_spawn(manager, invocation)
        record(root / "spawns", queue_ms=round((time.perf_counter_ns() - start) / 1e6, 3))
        return ready

    def counted(store):
        nonlocal scans, scan_ns
        start = time.perf_counter_ns()
        try:
            return scan(store)
        finally:
            scans += 1
            scan_ns += time.perf_counter_ns() - start

    async def tools(server):
        return [tool for tool in await listing(server) if tool.name in ("start_agent", "wait")]

    async def call(server, name, arguments, context=None):
        before, ns, selection = scans, scan_ns, seat_ns
        start = time.perf_counter_ns()
        tasks = arguments.get("tasks") or [{}]
        task = tasks[0]
        action = "resume" if name == "start_agent" and task.get("session_id") else name
        entry = dict(
            action=action,
            args_bytes=len(
                json.dumps(arguments, ensure_ascii=False, separators=(",", ":")).encode()
            ),
            ok=False,
        )
        try:
            if name not in ("start_agent", "wait"):
                raise ValueError("unexpected tool")
            if name == "start_agent":
                allowed = {
                    "prompt",
                    "cwd",
                    "seat",
                    "access",
                    "session_id",
                    "forward",
                    "forward_mode",
                }
                if (
                    len(tasks) != 1
                    or set(task) - allowed
                    or task.get("access") != "read"
                    or task.get("seat") not in (None, "auto", "reader")
                    or task.get("cwd", arguments.get("cwd", str(root / "work")))
                    != str(root / "work")
                ):
                    raise ValueError("expected one read-only task in the fixture")
            result = await original(server, name, arguments, context)
            payload = result.structured_content or {}
            updates = payload.get("wait", payload).get("updates", [])
            entry.update(
                ok=not result.is_error and (name == "wait" or bool(payload.get("invocation_id"))),
                reply_bytes=sum(len(c.text.encode()) for c in result.content),
                received=[
                    "ready" if u.get("output") == "READY" else "code"
                    for u in updates
                    if u.get("status") == "succeeded" and u.get("output") in ("READY", token)
                ],
                auto=payload.get("recommendation", {}).get("seat") == "reader",
            )
            return result
        finally:
            record(
                root / "calls",
                **entry,
                at_ns=start,
                seat_ms=round((seat_ns - selection) / 1e6, 3),
                scans=scans - before,
                scan_ms=round((scan_ns - ns) / 1e6, 3),
                ms=round((time.perf_counter_ns() - start) / 1e6, 3),
            )

    token = (root / "challenge").read_text()
    with (
        patch.object(CodeBuddyAdapter, "executable_path", lambda _: str(root / "fake")),
        patch.object(_Server, "list_tools", tools),
        patch.object(_Server, "call_tool", call),
        patch.object(Conversations, "scan", counted),
        patch.object(mcp_dispatch, "choose_auto_seat", timed_seat),
        patch.object(InvocationManager, "_wait_to_spawn", timed_spawn),
    ):
        main()


def events(root: Path, kind: str) -> list[dict[str, Any]]:
    path = root / kind
    return [json.loads(s) for s in path.read_text().splitlines()] if path.exists() else []


if __name__ == "__main__":
    base = Path(sys.argv[1]).resolve()
    if not (base / "challenge").is_file():
        raise SystemExit("run dispatch_evals.py")
    serve(base)
