"""Fixed MCP client and real employees. Read usage only for the returned session."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import dispatch_fixture as fixture
import dispatch_live as live
from mcp import Client, StdioServerParameters

from agentnave.models import Host
from agentnave.native_sessions import session_file, session_model


def settings(name):
    model, effort = live.PROFILES[name]
    if name == "agy":
        return "antigravity", {"model": f"{model}-{effort}"}
    return name, {"model": model, "effort": effort}


def serve(name: str):
    from agentnave.adapters import get_adapter
    from agentnave.mcp_server import main

    provider, wanted = settings(name)
    adapter = type(get_adapter(provider))
    prepare = adapter.prepare

    def measured(self, req):
        if any(req.provider_options.get(k) != v for k, v in wanted.items()) or not req.read_only:
            raise ValueError("unexpected employee profile")
        fixture.record(Path.cwd() / "prompts", prompt_bytes=len(req.prompt.encode()))
        return prepare(self, req)

    with patch.object(adapter, "prepare", measured):
        main()


def usage(provider: str, sid: str):
    path = session_file(Host(provider), sid)
    if not path:
        return {}
    rows = {}
    for line in path.read_bytes().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if provider == "antigravity":
            if row.get("source") == "MODEL":
                rows[row["step_index"]] = row
        elif provider == "codex":
            payload = row.get("payload") or {}
            if payload.get("type") == "token_count":
                total = (payload.get("info") or {}).get("total_token_usage")
                if total:
                    rows["total"] = total
        else:
            buddy = provider == "codebuddy"
            data = row.get("providerData" if buddy else "message") or {}
            key = data.get("messageId" if buddy else "id") if isinstance(data, dict) else None
            if key and data.get("usage"):
                rows[key] = data["usage"]
    fields = {}
    for info in rows.values():
        for key, value in info.items():
            if key.endswith(("_tokens", "Tokens")) and type(value) is int:
                fields[key] = fields.get(key, 0) + value
            if key in ("inputTokensDetails", "input_tokens_details"):
                for part in value if isinstance(value, list) else [value]:
                    if isinstance(part, dict) and type(part.get("cached_tokens")) is int:
                        fields["cached_tokens"] = (
                            fields.get("cached_tokens", 0) + part["cached_tokens"]
                        )
    return fields


def difference(current, previous):
    if not current or any(current.get(k, -1) < v for k, v in previous.items()):
        return None
    return {k: v - previous.get(k, 0) for k, v in current.items()}


async def evaluate(name: str, root: Path, token: str):
    try:
        async with asyncio.timeout(300):
            return await measure(name, root, token)
    except Exception as error:
        model, effort = live.PROFILES[name]
        return dict(
            profile=name, model=model, effort=effort, outcome="error", reason=type(error).__name__
        )


async def measure(name: str, root: Path, token: str):
    provider, options = settings(name)
    model, effort = live.PROFILES[name]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("T3CODE_", "AGENTNAVE_"))}
    env.update(
        AGENTNAVE_HOST="pi", AGENTNAVE_HOST_SESSION_ID="eval", AGENTNAVE_DATA_DIR=str(root / "data")
    )
    server = StdioServerParameters(command=sys.executable, args=[__file__, name], env=env, cwd=root)
    turns = []
    result = dict(profile=name, model=model, effort=effort, turns=turns, outcome="failed")
    sid = None
    previous = {}
    async with Client(server) as client:
        for stage in ("dispatch", "resume"):
            prompt = (
                f"Remember the code {token}. Do not use tools. Reply only READY."
                if not sid
                else "Do not use tools. Reply only with the code from my first message."
            )
            task = dict(access="read", prompt=prompt)
            if sid:
                task.update(session_id=sid)
            else:
                task.update(cwd=str(root / "work"), seat="auto")
            metrics = dict(stage=stage, brief_bytes=len(prompt.encode()))
            turns.append(metrics)
            start = time.perf_counter_ns()
            launched = await client.call_tool("start_agent", {"tasks": [task]})
            metrics["start_ms"] = round((time.perf_counter_ns() - start) / 1e6, 3)
            receipt = launched.structured_content or {}
            if (
                launched.is_error
                or receipt.get("provider") != provider
                or receipt.get("model") != options["model"]
            ):
                result["outcome"] = "launch_failed"
                break
            waited = await client.call_tool("wait", {}, read_timeout_seconds=160)
            metrics["total_ms"] = round((time.perf_counter_ns() - start) / 1e6, 3)
            metrics["wait_ms"] = round(metrics["total_ms"] - metrics["start_ms"], 3)
            metrics["reply_bytes"] = sum(
                len(c.text.encode()) for c in launched.content + waited.content
            )
            prompts = fixture.events(root, "prompts")
            if len(prompts) == len(turns):
                metrics.update(prompts[-1])
            updates = (waited.structured_content or {}).get("updates", [])
            if len(updates) != 1 or updates[0].get("invocation_id") != receipt["invocation_id"]:
                result["outcome"] = "wrong_delivery"
                break
            update = updates[0]
            if update["status"] != "succeeded":
                result["outcome"] = update["status"]
                break
            if not update.get("session_id") or (sid and sid != update["session_id"]):
                result["outcome"] = "wrong_session"
                break
            sid = update["session_id"]
            reported = session_model(Host(provider), sid)
            metrics["reported_model"] = reported
            current = usage(provider, sid)
            metrics["tokens"] = (
                difference(current, previous) if stage == "dispatch" or previous else None
            )
            if reported and not live.matches(name, reported):
                result["outcome"] = "model_mismatch"
                break
            previous = current
            if update["output"].strip() != ("READY" if stage == "dispatch" else token):
                result["outcome"] = "wrong_answer"
                break
        else:
            result["outcome"] = "pass"
    return result


if __name__ == "__main__":
    serve(sys.argv[1])
