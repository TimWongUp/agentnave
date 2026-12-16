"""Dispatch, inbox and native session continuity benchmark. Offline by default."""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import dispatch_fixture as fixture
import dispatch_live as live
import dispatch_workers as workers
from mcp import Client, StdioServerParameters


def setup(root: Path, history: int = 0, *, employee: str | None = None) -> str:
    data = root / "data"
    data.mkdir()
    (root / "work").mkdir()
    token = uuid.uuid4().hex[:12]
    provider, options = (
        workers.settings(employee) if employee else ("codebuddy", {"model": "fixture"})
    )
    seat = dict(
        id="reader",
        kind="custom",
        role="reader",
        description="reader",
        provider=provider,
        **options,
        access="read",
        difficulty="medium",
    )
    (data / "seats.json").write_text(json.dumps(dict(version=1, picker="decision", seats=[seat])))
    (data / "orchestration.json").write_text(json.dumps(dict(version=1, preset="split")))
    if employee:
        return token
    (root / "challenge").write_text(token)
    fake = root / "fake"
    fake.write_text(
        f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(Path(__file__).parent)!r})\n"
        f"from dispatch_fixture import worker, Path\nworker(Path({str(root)!r}))\n"
    )
    fake.chmod(0o700)
    if history:
        fixture.seed(data, history)
    return token


async def offline(root: Path, history: int, repeat: int) -> dict[str, Any]:
    token = setup(root, history)
    server = StdioServerParameters(
        command=sys.executable, args=[fixture.__file__, str(root)], cwd=root
    )
    samples = []
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
        schema = {
            t.name: len(t.model_dump_json(by_alias=True, exclude_none=True).encode()) for t in tools
        }

        async def invoke(name, **params):
            start = time.perf_counter_ns()
            async with asyncio.timeout(30):
                result = await client.call_tool(name, params)
            ms = round((time.perf_counter_ns() - start) / 1e6, 3)
            if result.is_error:
                raise RuntimeError(result.content)
            return result.structured_content, ms

        for _ in range(repeat):
            first = None
            sid = None
            for stage in ["dispatch", "resume", "attach"]:
                task = dict(prompt="Reply with the next code.", access="read")
                if stage == "dispatch":
                    task.update(cwd=str(root / "work"), seat="auto")
                else:
                    task.update(session_id=sid)
                if stage == "attach":
                    task.update(forward=[first], forward_mode="attach")
                started, launch_ms = await invoke("start_agent", tasks=[task])
                waited, wait_ms = await invoke("wait")
                received_ns = time.perf_counter_ns()
                [update] = waited["updates"]
                if (
                    update["status"] != "succeeded"
                    or update["invocation_id"] != started["invocation_id"]
                    or update["output"] != (token if sid else "READY")
                    or (sid and update["session_id"] != sid)
                ):
                    raise RuntimeError(update)
                if stage == "dispatch":
                    first = update["message_id"]
                    sid = update["session_id"]
                    if started["recommendation"]["seat"] != "reader":
                        raise RuntimeError("wrong seat")
                call, inbox = fixture.events(root, "calls")[-2:]
                employee = fixture.events(root, "workers")[-1]
                if employee["resume"] != (stage != "dispatch") or employee["attachment"] != (
                    stage == "attach"
                ):
                    raise RuntimeError(employee)
                queue_ms = fixture.events(root, "spawns")[-1]["queue_ms"]
                samples.append(
                    dict(
                        stage=stage,
                        start_ms=launch_ms,
                        seat_ms=call["seat_ms"],
                        wait_ms=wait_ms,
                        total_ms=round(launch_ms + wait_ms, 3),
                        spawn_wait_ms=queue_ms,
                        excluding_spawn_wait_ms=round(launch_ms + wait_ms - queue_ms, 3),
                        delivery_ms=round((received_ns - employee["ready_ns"]) / 1e6, 3),
                        start_scans=call["scans"],
                        start_scan_ms=call["scan_ms"],
                        wait_scans=inbox["scans"],
                        wait_scan_ms=inbox["scan_ms"],
                        args_bytes=call["args_bytes"] + inbox["args_bytes"],
                        receipt_bytes=call["reply_bytes"],
                        inbox_bytes=inbox["reply_bytes"],
                        prompt_bytes=employee["prompt_bytes"],
                    )
                )
    return summarize(history, schema, samples)


def summarize(history, schema, samples):
    stages = {}
    for stage in ("dispatch", "resume", "attach"):
        cold, *warm = [
            {k: v for k, v in s.items() if k != "stage"} for s in samples if s["stage"] == stage
        ]
        stages[stage] = dict(
            first=cold, median={k: round(statistics.median(s[k] for s in warm), 3) for k in cold}
        )
    return dict(
        history=history, schema_bytes=schema, warm_samples=len(samples) // 3 - 1, stages=stages
    )


def compare(current, reference):
    delta = {}
    for item, old in zip(current, reference, strict=True):
        if item["history"] != old["history"] or item["warm_samples"] != old["warm_samples"]:
            raise ValueError("history or sample count differs from baseline")
        for name, stage in item["stages"].items():
            prev = old["stages"][name]["median"]
            delta[f"{item['history']}/{name}"] = {
                k: round(v - prev[k], 3) for k, v in stage["median"].items()
            }
    return delta


def compare_live(current, reference):
    """Compare only successful runs on matching models. Preserve every status change."""
    delta = {}
    old = {row["profile"]: row for row in reference}
    for row in current:
        name = row["profile"]
        base = old[name]
        if any(row[k] != base[k] for k in ("model", "effort")):
            raise ValueError(f"model or effort changed for {name}")
        changes = {"before": base["outcome"], "after": row["outcome"]}
        delta[name] = changes
        if row["outcome"] != "pass" or base["outcome"] != "pass":
            continue
        for now, prev in zip(row.get("turns", [row]), base.get("turns", [base]), strict=True):
            stage = now.get("stage", "boss")
            if stage != prev.get("stage", "boss"):
                raise ValueError("different tasks")
            if now.get("reported_model") != prev.get("reported_model"):
                changes[stage] = "reported_model_changed"
                continue
            diff = {
                k: round(v - prev[k], 3)
                for k, v in now.items()
                if k.endswith(("_ms", "_bytes")) and k in prev
            }
            if "calls" in now:
                diff["tool_calls"] = len(now["calls"]) - len(prev["calls"])
            tokens = prev.get("tokens") or {}
            diff["tokens"] = {
                k: v - tokens[k] for k, v in (now.get("tokens") or {}).items() if k in tokens
            } or None
            changes[stage] = diff
    return delta


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        choices=("boss", "worker", "both"),
        help="Spend quota on the four fixed profiles per selected role",
    )
    parser.add_argument(
        "--compare", type=Path, help="Previous report or baseline JSON for the selected roles"
    )
    args = parser.parse_args()
    if sys.platform == "win32":
        parser.error("POSIX fixture required")
    report = {"version": 1}
    failed = False
    roles = ("boss", "worker") if args.live == "both" else (args.live or "offline",)
    old = json.loads(args.compare.read_text()) if args.compare else None
    if args.compare and (
        not old or old.get("version") != report["version"] or not all(role in old for role in roles)
    ):
        parser.error("expected a matching baseline for the selected roles")
    if args.live:
        for role in roles:
            profiles = []
            for name in live.PROFILES:
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp).resolve()
                    if role == "boss":
                        result = live.evaluate(name, root, setup(root))
                    else:
                        token = setup(root, employee=name)
                        result = await workers.evaluate(name, root, token)
                    profiles.append(result)
                    failed |= result["outcome"] != "pass"
            report[role] = profiles
            if old:
                report[role + "_delta"] = compare_live(profiles, old[role])
    else:
        results = []
        for history in (0, 2000):
            with tempfile.TemporaryDirectory() as tmp:
                results.append(await offline(Path(tmp).resolve(), history, 6))
        report["offline"] = results
        if old:
            report["median_delta"] = compare(results, old["offline"])
    print(json.dumps(report, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
