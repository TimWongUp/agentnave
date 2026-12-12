"""Run a single authorized boss CLI against the isolated dispatch fixture."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

import dispatch_fixture as fixture

from agentnave.processes import provider_environment

PROFILES = {
    "agy": ("gemini-4-hydrogen", "medium"),
    "codex": ("trae-cn/deepseek-v4.1-flash-max", "high"),
    "claude": ("sonnet", "medium"),
    "codebuddy": ("deepseek-v4.1-flash", "high"),
}


def command(name: str, root: Path, env: dict[str, str]) -> list[str]:
    model, effort = PROFILES[name]
    server = dict(command=sys.executable, args=[fixture.__file__, str(root)])
    config = json.dumps({"mcpServers": {"agn_eval": server}})
    if name == "codex":
        home = Path(env.get("CODEX_HOME", Path.home() / ".codex"))
        settings = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
        catalog = settings["model_catalog_json"]
        if model not in [
            x["slug"] for x in json.loads(Path(catalog).read_text(encoding="utf-8"))["models"]
        ]:
            raise ValueError("missing DeepSeek in Codex catalog")
        flags = {
            "model_catalog_json": catalog,
            "model_reasoning_effort": effort,
            "mcp_servers.agn_eval.command": server["command"],
            "mcp_servers.agn_eval.args": server["args"],
            "mcp_servers.agn_eval.required": True,
            "mcp_servers.agn_eval.default_tools_approval_mode": "approve",
        }
        base = settings.get("openai_base_url", "")
        if not re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+(/backend-api/codex)?/?", base):
            raise ValueError("expected local Codex model gateway")
        flags["openai_base_url"] = base
        return [
            name,
            "exec",
            "--json",
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--model",
            model,
            "--disable",
            "apps",
            "--disable",
            "multi_agent",
            "--disable",
            "shell_tool",
            *[s for key, val in flags.items() for s in ("-c", f"{key}={json.dumps(val)}")],
            "-",
        ]
    args = [name, "--model", model, "--effort", effort, "--output-format", "stream-json"]
    if name == "agy":
        home = root / ".gemini"
        (home / "config").mkdir(parents=True)
        (home / "config/mcp_config.json").write_text(config)
        (home / "antigravity-cli").symlink_to(
            Path.home() / ".gemini/antigravity-cli", target_is_directory=True
        )
        env.update(HOME=str(root), GEMINI_HOME=str(home))
        return [*args, "--disable-slash-commands", "--print"]
    file = root / "servers.json"
    file.write_text(config)
    lookup = ["ToolSearch", "DeferExecuteTool"] if name == "codebuddy" else []
    return [
        *args,
        "--print",
        "--verbose",
        "--no-session-persistence",
        "--tools",
        ",".join(lookup),
        "--strict-mcp-config",
        "--mcp-config",
        str(file),
        "--allowedTools",
        *lookup,
        "mcp__agn_eval__start_agent",
        "mcp__agn_eval__wait",
    ]


def parse(name: str, rows: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    reported = None
    text = ""
    usage = {}
    steps = None
    for row in rows:
        if row.get("event") == "init":
            reported = row.get("init", {}).get("model")
        if row.get("subtype") == "init":
            reported = row.get("model")
        if row.get("event") == "result" or row.get("type") == "result":
            result = row["result"] if name == "agy" else row
            text = result.get("response" if name == "agy" else "result", "")
            usage = result.get("usage") or {}
            steps = result.get("num_turns")
        if (
            row.get("type") == "item.completed"
            and row.get("item", {}).get("type") == "agent_message"
        ):
            text = row["item"].get("text", "")
        if row.get("type") == "turn.completed":
            usage = row.get("usage") or {}
    tokens = {k: v for k, v in usage.items() if k.endswith("_tokens") and type(v) is int}
    return text.strip(), dict(reported_model=reported, tokens=tokens or None, native_turns=steps)


def execute(name: str, root: Path):
    env = provider_environment((name,))
    cmd = command(name, root, env)
    prompt = (
        f"仅用 agn_eval 的 start_agent 和 wait 完成以下任务。工作目录为 {root / 'work'}。"
        "调用 start_agent 时每次传一个元素的 tasks 数组，优先 wait=true。自动选位派一个只读员工，让它返回就绪标记。收到 READY 后，在同一个员工会话中只读续接一次，"
        "让它给出验证码。收到后只输出验证码。不要用其他工具，不要自行作答。"
    )
    if name == "agy":
        cmd.append(prompt)
    start = time.perf_counter_ns()
    with subprocess.Popen(
        cmd,
        env=env,
        cwd=root / "work",
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as proc:
        try:
            out, err = proc.communicate(b"" if name == "agy" else prompt.encode(), timeout=90)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
    wall = round((time.perf_counter_ns() - start) / 1e6)
    rows: list[dict[str, Any]] = []
    for line in out.splitlines():
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
        except ValueError:
            pass
    answer, metrics = parse(name, rows)
    metrics.update(
        wall_ms=wall,
        exit_code=proc.returncode,
        malformed_calls=err.count(b"failed to parse tool call arguments"),
    )
    return start, answer, metrics


def score(calls, workers, correct):
    if not calls:
        return "no_calls"
    if not workers:
        return "no_dispatch"
    if [w["resume"] for w in workers] != [False, True]:
        return "wrong_session_or_count"
    if not any(c.get("auto") for c in calls if c["action"] == "start_agent"):
        return "no_auto_seat"
    delivered = []
    for call in calls:
        if call["action"] == "resume" and call["ok"] and delivered != ["ready"]:
            return "premature_resume"
        delivered.extend(call.get("received", []))
    if delivered != ["ready", "code"]:
        return "wrong_delivery"
    return "pass" if correct else "wrong_answer"


def matches(name, reported):
    model, effort = PROFILES[name]
    return (
        reported == model
        or (name == "claude" and reported.startswith("claude-sonnet-"))
        or (name == "agy" and reported == f"{model}-{effort}")
    )


def evaluate(name: str, root: Path, token: str):
    model, effort = PROFILES[name]
    data = dict(profile=name, model=model, effort=effort)
    try:
        start, answer, metrics = execute(name, root)
    except (OSError, KeyError, ValueError) as exc:
        return dict(**data, outcome="setup_error", reason=type(exc).__name__)
    calls = fixture.events(root, "calls")
    workers = fixture.events(root, "workers")
    for worker in workers:
        worker.pop("ready_ns", None)
    status = score(calls, workers, answer == token)
    reported = metrics["reported_model"]
    if metrics["exit_code"]:
        status = "timeout" if metrics["exit_code"] == -signal.SIGKILL else "cli_error"
    elif reported and not matches(name, reported):
        status = "model_mismatch"
    for c in calls:
        c.pop("seat_ms", None)  # Only the controlled offline client isolates the selector.
        c["offset_ms"] = round((c.pop("at_ns") - start) / 1e6, 3)
    return dict(
        **data,
        **metrics,
        outcome=status,
        calls=calls,
        workers=workers,
        args_bytes=sum(c["args_bytes"] for c in calls),
        reply_bytes=sum(c.get("reply_bytes", 0) for c in calls),
    )
