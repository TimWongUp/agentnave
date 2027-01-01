"""Unit and end-to-end tests for the generic ``agentnave.acp_core`` package.

All tests drive a local fake standard ACP stdio server (no ``agy`` version
headers, no Antigravity native transcript files, no real external CLIs).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from agentnave.acp_core import (
    Connection,
    Prompts,
    RpcError,
    Turn,
    cancel_turn,
    classify_failure,
    configure,
    current_model_effort,
    extract_usage,
    open_session,
    run_turn,
)
from agentnave.agy_acp.outcome import failure as agy_failure
from agentnave.agy_acp.protocol import configure as agy_configure
from agentnave.agy_acp.protocol import (
    current_model_effort as agy_current_model_effort,
)
from agentnave.agy_acp.protocol import open_session as agy_open_session
from agentnave.native_prompts import (
    PROMPT_INPUT_CHARS,
    PROMPT_PREVIEW_CHARS,
    prompt_from_event,
)

_FAKE_STANDARD_ACP = r"""
import json, os, sys

def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

def update(sid, update_type, **fields):
    send(
        method="session/update",
        params={"sessionId": sid, "update": {"sessionUpdate": update_type, **fields}},
    )

case = os.environ.get("FAKE_ACP_CASE", "standard")
session_id = "std-session-1"
options_state = {"model": "std-model-a", "mode": "default"}
cancelled = False
prompt_count = 0

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    params = msg.get("params") or {}
    rid = msg.get("id")

    if method == "initialize":
        if case == "bad-proto":
            send(id=rid, result={"protocolVersion": 2, "agentInfo": {"name": "generic-acp"}})
        elif case == "old-agy":
            send(id=rid, result={"protocolVersion": 1, "agentInfo": {"name": "agy", "version": "1.5.0"}})
        else:
            # Standard ACP server: no agy version field at all.
            send(id=rid, result={"protocolVersion": 1, "agentInfo": {"name": "generic-acp"}})
    elif method == "session/new":
        send(
            id=rid,
            result={
                "sessionId": session_id,
                "models": {
                    "currentModelId": options_state["model"],
                    "availableModels": [
                        {"modelId": "std-model-a"},
                        {"modelId": "std-model-b"},
                    ],
                },
                "modes": {
                    "currentModeId": options_state["mode"],
                    "availableModes": [
                        {"id": "default"},
                        {"id": "plan"},
                    ],
                },
                "configOptions": [
                    {
                        "id": "model",
                        "category": "model",
                        "currentValue": options_state["model"],
                        "options": [{"value": "std-model-a"}, {"value": "std-model-b"}],
                    }
                ],
            },
        )
    elif method == "session/load":
        session_id = params["sessionId"]
        if case == "load-null":
            send(id=rid, result=None)
        elif case == "load-different-id":
            send(id=rid, result={"sessionId": "other-session-id"})
        else:
            send(
                id=rid,
                result={
                    "sessionId": session_id,
                    "models": {"currentModelId": options_state["model"]},
                    "modes": {"currentModeId": options_state["mode"]},
                    "configOptions": [
                        {
                            "id": "model",
                            "category": "model",
                            "currentValue": options_state["model"],
                            "options": [{"value": "std-model-a"}, {"value": "std-model-b"}],
                        }
                    ],
                },
            )
    elif method == "session/set_config_option":
        cid = params.get("configId")
        val = params.get("value")
        if cid == "model" and val in ("std-model-a", "std-model-b"):
            options_state["model"] = val
            send(
                id=rid,
                result={
                    "models": {"currentModelId": val},
                    "configOptions": [
                        {
                            "id": "model",
                            "category": "model",
                            "currentValue": val,
                            "options": [{"value": "std-model-a"}, {"value": "std-model-b"}],
                        }
                    ],
                },
            )
        else:
            send(id=rid, error={"code": -32602, "message": "invalid option"})
    elif method == "session/set_mode":
        mode_id = params.get("modeId")
        if mode_id in ("default", "plan"):
            options_state["mode"] = mode_id
            send(id=rid, result={"modes": {"currentModeId": mode_id}})
        else:
            send(id=rid, error={"code": -32602, "message": "invalid mode"})
    elif method == "session/cancel":
        cancelled = True
    elif method == "session/prompt":
        prompt_count += 1
        sid = params["sessionId"]
        prompt_text = "".join(block.get("text", "") for block in params.get("prompt", []))
        if case == "wait-cancel":
            update(sid, "agent_message_chunk", content={"type": "text", "text": "working..."})
            # Wait for session/cancel notification from client.
            for extra in sys.stdin:
                extra = extra.strip()
                if not extra:
                    continue
                em = json.loads(extra)
                if em.get("method") == "session/cancel":
                    send(id=rid, result={"stopReason": "cancelled"})
                    break
            continue

        if case == "midstream-usage":
            update(sid, "agent_message_chunk", content={"type": "text", "text": "Hello "})
            update(sid, "usage_update", size=200000, used=12345)
            update(
                sid,
                "usage_update",
                usage={"inputTokens": 50, "outputTokens": 12, "costUSD": 0.25},
            )
            update(sid, "agent_message_chunk", content={"type": "text", "text": "world"})
            send(
                id=rid,
                result={
                    "stopReason": "end_turn",
                    "usage": {"totalTokens": 62},
                },
            )
            continue

        if case == "two-permissions":
            send(
                id=9011,
                method="session/request_permission",
                params={
                    "sessionId": sid,
                    "toolCall": {"toolCallId": "call-p1", "kind": "execute"},
                    "options": [
                        {"optionId": "allow-p1", "kind": "allow_once", "name": "Allow"},
                        {"optionId": "deny-p1", "kind": "reject_once", "name": "Deny"},
                    ],
                },
            )
            send(
                id=9012,
                method="session/request_permission",
                params={
                    "sessionId": sid,
                    "toolCall": {"toolCallId": "call-p2", "kind": "execute"},
                    "options": [
                        {"optionId": "allow-p2", "kind": "allow_once", "name": "Allow"},
                        {"optionId": "deny-p2", "kind": "reject_once", "name": "Deny"},
                    ],
                },
            )
            outcomes = {}
            while len(outcomes) < 2:
                extra = sys.stdin.readline()
                if not extra:
                    break
                em = json.loads(extra)
                if em.get("id") in (9011, 9012):
                    outcome = (em.get("result") or {}).get("outcome") or {}
                    outcomes[em["id"]] = outcome.get("optionId") or outcome.get("outcome")
            update(
                sid,
                "agent_message_chunk",
                content={"type": "text", "text": json.dumps([outcomes.get(9011), outcomes.get(9012)])},
            )
            send(id=rid, result={"stopReason": "end_turn"})
            continue

        if case == "refusal":
            send(id=rid, result={"stopReason": "refusal"})
            continue

        if case == "permission-cancel":
            send(
                id=9002,
                method="session/request_permission",
                params={
                    "sessionId": sid,
                    "toolCall": {"toolCallId": "call-wait", "kind": "execute"},
                    "options": [
                        {"optionId": "opt-allow", "kind": "allow_once", "name": "Allow"},
                        {"optionId": "opt-deny", "kind": "reject_once", "name": "Deny"},
                    ],
                },
            )
            # Server waits for BOTH permission reply and session/cancel before ending.
            got_perm = False
            got_cancel = False
            for extra in sys.stdin:
                extra = extra.strip()
                if not extra:
                    continue
                em = json.loads(extra)
                if em.get("id") == 9002:
                    outcome = (em.get("result") or {}).get("outcome") or {}
                    assert outcome.get("outcome") == "cancelled", em
                    got_perm = True
                elif em.get("method") == "session/cancel":
                    got_cancel = True
                if got_perm and got_cancel:
                    send(id=rid, result={"stopReason": "cancelled"})
                    break
            continue

        if case == "permission":
            update(
                sid,
                "tool_call",
                toolCallId="call-perm",
                kind="execute",
                title="run_shell",
                status="pending",
                rawInput={"cmd": "echo hi"},
            )
            send(
                id=9001,
                method="session/request_permission",
                params={
                    "sessionId": sid,
                    "toolCall": {"toolCallId": "call-perm", "kind": "execute"},
                    "options": [
                        {"optionId": "opt-allow", "kind": "allow_once", "name": "Allow"},
                        {"optionId": "opt-deny", "kind": "reject_once", "name": "Deny"},
                    ],
                },
            )
            decision_line = sys.stdin.readline()
            decision = json.loads(decision_line)
            outcome = (decision.get("result") or {}).get("outcome") or {}
            chosen = outcome.get("optionId") or outcome.get("outcome")
            update(sid, "tool_call_update", toolCallId="call-perm", status="completed")
            update(sid, "agent_message_chunk", content={"type": "text", "text": f"perm={chosen}"})
            send(id=rid, result={"stopReason": "end_turn"})
            continue

        # Standard streaming: thought -> tool -> text -> non-token window usage -> real token usage
        update(sid, "agent_thought_chunk", content={"type": "text", "text": "thinking..."})
        update(
            sid,
            "tool_call",
            toolCallId="tool-1",
            kind="read",
            title="read_file",
            status="in_progress",
        )
        update(sid, "tool_call_update", toolCallId="tool-1", status="completed")
        update(
            sid,
            "agent_message_chunk",
            content={
                "type": "text",
                "text": json.dumps(
                    {
                        "sid": sid,
                        "prompt": prompt_text,
                        "count": prompt_count,
                        "options": options_state,
                    }
                ),
            },
        )
        # Non-token context window occupancy update: must be ignored safely.
        update(sid, "usage_update", size=200000, used=12345)
        if case != "window-only-usage":
            update(
                sid,
                "usage_update",
                usage={
                    "inputTokens": 120,
                    "outputTokens": 45,
                    "cachedInputTokens": 30,
                    "totalTokens": 165,
                    "costUSD": 0.0025,
                },
            )
        send(id=rid, result={"stopReason": "end_turn"})
"""


def _write_fake_acp(tmp_path: Path) -> Path:
    script = tmp_path / "fake_acp_server.py"
    script.write_text(_FAKE_STANDARD_ACP, encoding="utf-8")
    return script


@pytest.mark.parametrize("rejected", [True, False])
def test_no_model_list_does_not_imply_unavailability(rejected: bool) -> None:
    conn = Mock(spec=Connection)
    if rejected:
        conn.call.side_effect = RpcError(
            "session/set_config_option", {"code": -32602, "message": "invalid option"}
        )
    else:
        conn.call.return_value = {"models": {"currentModelId": "previous"}}
    with pytest.raises(ValueError) as failure:
        agy_configure(conn, "sid", {}, {"model": "wanted"})
    conn.call.assert_called_once()
    message = str(failure.value)
    assert "Antigravity session initialization returned no available model list" in message
    assert "Cannot confirm requested model 'wanted'" in message and "is unavailable" not in message
    assert ("-32602): invalid option" if rejected else "Current model: previous") in message


@pytest.mark.parametrize("rejected", [True, False])
def test_agy_family_listed_alongside_effort_slug(rejected: bool) -> None:
    conn = Mock(spec=Connection)
    session = {
        "models": {"availableModels": [{"modelId": "gemini-example-low"}]},
        "configOptions": [{"id": "model", "options": [{"value": "gemini-example"}]}],
    }
    if rejected:
        conn.call.side_effect = RpcError(
            "session/set_config_option", {"code": -32602, "message": "invalid effort"}
        )
    else:
        conn.call.return_value = {
            "models": {
                "currentModelId": "previous",
                "availableModels": [{"modelId": "gemini-example-low"}],
            }
        }
    with pytest.raises(ValueError) as failure:
        agy_configure(conn, "sid", session, {"model": "gemini-example"})
    conn.call.assert_called_once()
    message = str(failure.value)
    assert "ACP did not confirm setting model 'gemini-example'" in message
    assert ("-32602): invalid effort" if rejected else "Current model: previous") in message


@pytest.mark.parametrize("source", ["initial", "changed"])
@pytest.mark.parametrize("listed", [True, False])
def test_unconfirmed_model_uses_reported_options(source: str, listed: bool) -> None:
    conn = Mock(spec=Connection)
    options = [{"value": "wanted" if listed else "wanted-plus"}, {"value": "other"}]
    entry = {"id": "model", "options": options, "currentValue": "other"}
    session = {"configOptions": [entry]} if source == "initial" else {}
    conn.call.return_value = (
        {"configOptions": [entry]}
        if source == "changed"
        else {"models": {"currentModelId": "other"}}
    )
    with pytest.raises(ValueError) as failure:
        configure(conn, "sid", session, {"model": "wanted"})
    conn.call.assert_called_once()
    message = str(failure.value)
    if listed:
        assert "ACP did not confirm setting model 'wanted'" in message
        assert "Current model: other" in message and "unavailable" not in message
    else:
        assert "model 'wanted' is unavailable. Available: wanted-plus, other" in message


def test_generic_initialize_new_and_prompt_streaming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "standard")
    events: list[dict[str, Any]] = []
    conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, session = open_session(conn, str(tmp_path))
        assert sid == "std-session-1"
        configure(conn, sid, session, {"model": "std-model-b", "mode": "plan"})
        turn = Turn(sid=sid, connection=conn, fallback_model="std-model-b", emit_fn=events.append)
        result = run_turn(turn, "hello acp")
    finally:
        conn.close()

    res = result["result"]
    assert res["status"] == "SUCCESS"
    assert res["conversation_id"] == "std-session-1"
    body = json.loads(res["response"])
    assert body == {
        "sid": "std-session-1",
        "prompt": "hello acp",
        "count": 1,
        "options": {"model": "std-model-b", "mode": "plan"},
    }
    assert res["usage"] == {
        "input_tokens": 120,
        "output_tokens": 45,
        "cached_input_tokens": 30,
        "total_tokens": 165,
        "cost_usd": 0.0025,
    }
    step_types = [e["step_update"]["step_type"] for e in events if e.get("event") == "step_update"]
    assert "thinking" in step_types
    assert "tool" in step_types
    assert "agent_response" in step_types


def test_generic_session_load_preserves_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "standard")
    conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, _session = open_session(conn, str(tmp_path), "resumed-42")
        assert sid == "resumed-42"
        turn = Turn(sid=sid, connection=conn, emit_fn=lambda _e: None)
        result = run_turn(turn, "continue")
    finally:
        conn.close()

    res = result["result"]
    assert res["status"] == "SUCCESS"
    assert res["conversation_id"] == "resumed-42"
    assert json.loads(res["response"])["sid"] == "resumed-42"


def test_usage_update_ignores_non_token_window_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert extract_usage({"size": 200000, "used": 12345}) is None
    assert extract_usage({"usage": {"contextWindow": 128000, "usedPercent": 42}}) is None
    assert extract_usage({"input_tokens": 10, "output_tokens": 5}) == {
        "input_tokens": 10,
        "output_tokens": 5,
    }

    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "window-only-usage")
    conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, _session = open_session(conn, str(tmp_path))
        turn = Turn(sid=sid, connection=conn, emit_fn=lambda _e: None)
        result = run_turn(turn, "check usage")
    finally:
        conn.close()

    assert result["result"]["status"] == "SUCCESS"
    assert "usage" not in result["result"]


def test_permission_auto_allow_and_boss_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "permission")

    # 1. Auto-allow policy resolves permission without emitting agentnave_prompt.
    auto_events: list[dict[str, Any]] = []
    conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, _session = open_session(conn, str(tmp_path))
        turn = Turn(
            sid=sid,
            connection=conn,
            permission_policy="allow_all",
            emit_fn=auto_events.append,
        )
        result = run_turn(turn, "run tool")
    finally:
        conn.close()

    assert result["result"]["status"] == "SUCCESS"
    assert result["result"]["response"] == "perm=opt-allow"
    assert not [e for e in auto_events if e.get("type") == "agentnave_prompt"]

    # 2. Ask policy relays permission to boss and feeds back boss answer.
    boss_events: list[dict[str, Any]] = []
    conn2 = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid2, _session2 = open_session(conn2, str(tmp_path))

        def on_emit(event: dict[str, Any]) -> None:
            boss_events.append(event)
            if event.get("type") == "agentnave_prompt":
                conn2.inbox.put(
                    (
                        "stdin",
                        {
                            "type": "agentnave_answer",
                            "prompt_id": event["prompt_id"],
                            "decision": "deny",
                        },
                    )
                )

        turn2 = Turn(sid=sid2, connection=conn2, permission_policy="ask", emit_fn=on_emit)
        result2 = run_turn(turn2, "run tool")
    finally:
        conn2.close()

    assert result2["result"]["status"] == "SUCCESS"
    assert result2["result"]["response"] == "perm=opt-deny"
    prompts = [e for e in boss_events if e.get("type") == "agentnave_prompt"]
    assert len(prompts) == 1 and prompts[0]["kind"] == "permission"


def test_prompts_deny_all_policy() -> None:
    sent: list[dict[str, Any]] = []

    class _FakeConn:
        def send(self, **msg: Any) -> None:
            sent.append(msg)

        def reject(self, msg: dict[str, Any]) -> None:
            sent.append({"rejected": msg})

    emitted: list[dict[str, Any]] = []
    prompts = Prompts(
        connection=_FakeConn(),  # type: ignore[arg-type]
        emit=emitted.append,
        permission_policy="deny_all",
    )
    prompts.ask(
        {
            "id": 7,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "c1", "kind": "execute"},
                "options": [
                    {"optionId": "allow-1", "kind": "allow_once"},
                    {"optionId": "deny-1", "kind": "reject_once"},
                ],
            },
        },
        "s1",
        "shell",
        {"cmd": "rm -rf"},
    )
    assert emitted == []
    assert sent == [{"id": 7, "result": {"outcome": {"outcome": "selected", "optionId": "deny-1"}}}]


def test_prompts_long_permission_input_masks_and_marks_truncation() -> None:
    sent: list[dict[str, Any]] = []

    class _FakeConn:
        def send(self, **msg: Any) -> None:
            sent.append(msg)

        def reject(self, msg: dict[str, Any]) -> None:
            sent.append({"rejected": msg})

    emitted: list[dict[str, Any]] = []
    prompts = Prompts(
        connection=_FakeConn(),  # type: ignore[arg-type]
        emit=emitted.append,
        permission_policy="ask",
    )
    long_raw = {"token": "safe-fake-secret", "command": "x" * 300_000}
    prompts.ask(
        {
            "id": 8,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "c1", "kind": "execute", "rawInput": long_raw},
                "options": [
                    {"optionId": "allow-1", "kind": "allow_once"},
                    {"optionId": "deny-1", "kind": "reject_once"},
                ],
            },
        },
        "s1",
        "shell",
        None,
    )
    prompts.ask(
        {
            "id": 9,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "c2", "kind": "execute", "rawInput": {"cmd": "ls"}},
                "options": [{"optionId": "allow-1", "kind": "allow_once"}],
            },
        },
        "s1",
        "shell",
        None,
    )
    prompts.ask(
        {
            "id": 10,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "interaction_1", "title": "Pick one"},
                "options": [{"optionId": "o1", "name": "Yes", "kind": "allow_once"}],
            },
        },
        "s1",
        "shell",
        None,
    )

    assert len(emitted) == 3
    long_event, short_event, question_event = emitted
    expected_whole = len('{"token": "****", "command": ""}') + 300_000
    assert len(str(long_event["tool_input"])) == PROMPT_INPUT_CHARS
    assert long_event["tool_input_chars"] == expected_whole
    assert "safe-fake-secret" not in str(long_event["tool_input"])

    parsed = prompt_from_event(long_event)
    assert parsed is not None
    assert parsed.truncated == {
        "shown_chars": PROMPT_PREVIEW_CHARS,
        "total_chars": expected_whole,
    }
    assert len(parsed.full_input) == PROMPT_INPUT_CHARS
    assert "safe-fake-secret" not in parsed.full_input

    assert "tool_input_chars" not in short_event
    assert short_event["tool_input"] == '{"cmd": "ls"}'
    assert question_event["kind"] == "question"
    assert question_event["tool_input"] == ""
    assert "tool_input_chars" not in question_event


def test_session_cancel_returns_cancelled_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "wait-cancel")
    conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, _session = open_session(conn, str(tmp_path))

        def on_emit(event: dict[str, Any]) -> None:
            if (
                event.get("event") == "step_update"
                and event["step_update"].get("step_type") == "agent_response"
            ):
                cancel_turn(conn, sid)

        turn = Turn(sid=sid, connection=conn, emit_fn=on_emit)
        result = run_turn(turn, "long work")
    finally:
        conn.close()

    assert result["result"]["status"] == "CANCELLED"
    assert "cancelled" in str(result["result"]["error"]).lower()


def test_agy_acp_rejects_old_version_while_acp_core_accepts_standard_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "old-agy")

    conn_core = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, _session = open_session(conn_core, str(tmp_path))
        assert sid == "std-session-1"
    finally:
        conn_core.close()

    conn_agy = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        with pytest.raises(ValueError, match=r"requires agy 1\.5\.1"):
            agy_open_session(conn_agy, str(tmp_path), None)
    finally:
        conn_agy.close()


def test_cli_entrypoint_end_to_end(tmp_path: Path) -> None:
    script = _write_fake_acp(tmp_path)
    run_env = {**os.environ, "FAKE_ACP_CASE": "standard"}

    # 1. Default one-shot CLI run: python -m agentnave.acp_core -- <cmd>
    turn_payload = json.dumps(
        {"prompt": "cli hello", "cwd": str(tmp_path), "model": "std-model-b", "mode": "plan"}
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "agentnave.acp_core",
            "--permission-mode",
            "allow_all",
            "--",
            sys.executable,
            "-u",
            str(script),
        ],
        input=turn_payload + "\n",
        capture_output=True,
        text=True,
        env=run_env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    init_events = [e for e in events if e.get("event") == "init"]
    result_events = [e for e in events if e.get("event") == "result"]
    assert init_events == [{"event": "init", "conversation_id": "std-session-1"}]
    assert len(result_events) == 1
    res = result_events[0]["result"]
    assert res["status"] == "SUCCESS"
    assert res["usage"]["input_tokens"] == 120
    assert json.loads(res["response"])["prompt"] == "cli hello"

    # 2. Cold resume via session/load through CLI entrypoint
    resume_payload = json.dumps({"prompt": "second", "cwd": str(tmp_path), "session_id": "cold-99"})
    proc2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "agentnave.acp_core",
            "--",
            sys.executable,
            "-u",
            str(script),
        ],
        input=resume_payload + "\n",
        capture_output=True,
        text=True,
        env=run_env,
        timeout=15,
        check=False,
    )
    assert proc2.returncode == 0, proc2.stderr
    events2 = [json.loads(line) for line in proc2.stdout.splitlines() if line.strip()]
    res2 = [e for e in events2 if e.get("event") == "result"][0]["result"]
    assert res2["status"] == "SUCCESS"
    assert res2["conversation_id"] == "cold-99"
    assert json.loads(res2["response"])["sid"] == "cold-99"


def test_session_load_null_and_different_id_preserve_requested_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_fake_acp(tmp_path)
    for case in ("load-null", "load-different-id"):
        monkeypatch.setenv("FAKE_ACP_CASE", case)
        conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
        try:
            sid, _session = open_session(conn, str(tmp_path), "requested-77")
            assert sid == "requested-77"
            turn = Turn(sid=sid, connection=conn, emit_fn=lambda _e: None)
            result = run_turn(turn, "hello")
        finally:
            conn.close()
        assert result["result"]["status"] == "SUCCESS"
        assert result["result"]["conversation_id"] == "requested-77"


def test_midstream_usage_update_does_not_truncate_and_prompt_response_usage_extracted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "midstream-usage")
    conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, _session = open_session(conn, str(tmp_path))
        turn = Turn(sid=sid, connection=conn, emit_fn=lambda _e: None)
        result = run_turn(turn, "concat")
    finally:
        conn.close()

    res = result["result"]
    assert res["status"] == "SUCCESS"
    assert res["response"] == "Hello world"
    assert res["usage"] == {
        "input_tokens": 50,
        "output_tokens": 12,
        "cost_usd": 0.25,
        "total_tokens": 62,
    }


def test_standard_refusal_not_misclassified_as_quota_while_agy_keeps_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert classify_failure("refusal", None) == ("FAILED", "ACP refused the turn")
    agy_res = agy_failure("refusal", None)
    assert agy_res is not None and agy_res[0] == "BLOCKED" and "quota exhausted" in agy_res[1]

    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "refusal")
    conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, _session = open_session(conn, str(tmp_path))
        turn = Turn(sid=sid, connection=conn, emit_fn=lambda _e: None)
        result = run_turn(turn, "refuse me")
    finally:
        conn.close()

    assert result["result"]["status"] == "FAILED"
    assert "quota" not in str(result["result"]["error"]).lower()


def test_current_model_effort_does_not_invent_suffix_without_models() -> None:
    payload = {
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "gpt-5"},
            {"id": "thought_level", "category": "thought_level", "currentValue": "high"},
        ]
    }
    assert current_model_effort(payload) == ("gpt-5", "high")
    assert agy_current_model_effort(payload) == ("gpt-5-high", "high")

    # When currentModelId == family and availableModels is absent, agy keeps (family, None).
    native_family_payload = {
        "models": {"currentModelId": "m"},
        "configOptions": [
            {"id": "model", "category": "model", "currentValue": "m"},
            {"id": "thought_level", "category": "thought_level", "currentValue": "high"},
        ],
    }
    assert current_model_effort(native_family_payload) == ("m", "high")
    assert agy_current_model_effort(native_family_payload) == ("m", None)


def test_allow_all_never_selects_persistent_and_interaction_stays_isolated() -> None:
    sent: list[dict[str, Any]] = []
    emitted: list[dict[str, Any]] = []

    class _FakeConn:
        stdin_eof = False

        def send(self, **msg: Any) -> None:
            sent.append(msg)

        def reject(self, msg: dict[str, Any]) -> None:
            sent.append({"rejected": msg})

    prompts = Prompts(
        connection=_FakeConn(),  # type: ignore[arg-type]
        emit=emitted.append,
        permission_policy="allow_all",
    )
    # Only allow_always offered -> must cancel rather than persist rule (ADR-0057).
    prompts.ask(
        {
            "id": 11,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "c-persist", "kind": "execute"},
                "options": [{"optionId": "always-1", "kind": "allow_always"}],
            },
        },
        "s1",
        "shell",
        {},
    )
    assert sent == [{"id": 11, "result": {"outcome": {"outcome": "cancelled"}}}]
    assert emitted == []

    # interaction_ question must still be relayed to boss even under allow_all.
    sent.clear()
    prompts.ask(
        {
            "id": 12,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s1",
                "toolCall": {"toolCallId": "interaction_1", "title": "Pick one"},
                "options": [{"optionId": "opt-a", "kind": "allow_once", "name": "A"}],
            },
        },
        "s1",
        "ask_question",
        {},
    )
    assert sent == []
    assert len(emitted) == 1 and emitted[0]["kind"] == "question"


def test_agentnave_cancel_cancels_pending_permission_without_deadlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _write_fake_acp(tmp_path)
    monkeypatch.setenv("FAKE_ACP_CASE", "permission-cancel")
    events: list[dict[str, Any]] = []
    conn = Connection([sys.executable, "-u", str(script)], str(tmp_path), read_stdin=False)
    try:
        sid, _session = open_session(conn, str(tmp_path))

        def on_emit(event: dict[str, Any]) -> None:
            events.append(event)
            if event.get("type") == "agentnave_prompt":
                conn.inbox.put(("stdin", {"type": "agentnave_cancel"}))

        turn = Turn(sid=sid, connection=conn, permission_policy="ask", emit_fn=on_emit)
        result = run_turn(turn, "wait for perm")
    finally:
        conn.close()

    assert result["result"]["status"] == "CANCELLED"
    closed = [e for e in events if e.get("type") == "agentnave_prompt_closed"]
    assert len(closed) == 1


def test_cli_one_shot_stdin_eof_does_not_hang_on_permission_and_keep_alive_reuses_session(
    tmp_path: Path,
) -> None:
    script = _write_fake_acp(tmp_path)

    # 1. One-shot with closed stdin + permission request -> auto-cancels permission and exits.
    turn_payload = json.dumps({"prompt": "need perm", "cwd": str(tmp_path)})
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "agentnave.acp_core",
            "--",
            sys.executable,
            "-u",
            str(script),
        ],
        input=turn_payload + "\n",
        capture_output=True,
        text=True,
        env={**os.environ, "FAKE_ACP_CASE": "permission"},
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    res = [e for e in events if e.get("event") == "result"][0]["result"]
    assert res["status"] == "SUCCESS"
    assert res["response"] == "perm=cancelled"

    # 2. Keep-alive serves multiple turns on the same session.
    proc_ka = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "agentnave.acp_core",
            "--keep-alive",
            "--",
            sys.executable,
            "-u",
            str(script),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "FAKE_ACP_CASE": "standard"},
    )
    assert proc_ka.stdin is not None and proc_ka.stdout is not None
    try:
        proc_ka.stdin.write(json.dumps({"prompt": "turn 1", "cwd": str(tmp_path)}) + "\n")
        proc_ka.stdin.flush()
        first_res: dict[str, Any] | None = None
        while line := proc_ka.stdout.readline():
            ev = json.loads(line)
            if ev.get("event") == "result":
                first_res = ev["result"]
                break
        assert first_res is not None
        assert json.loads(first_res["response"])["count"] == 1

        proc_ka.stdin.write(
            json.dumps(
                {
                    "prompt": "turn 2",
                    "cwd": str(tmp_path),
                    "session_id": first_res["conversation_id"],
                }
            )
            + "\n"
        )
        proc_ka.stdin.flush()
        second_res: dict[str, Any] | None = None
        while line := proc_ka.stdout.readline():
            ev = json.loads(line)
            if ev.get("event") == "result":
                second_res = ev["result"]
                break
        assert second_res is not None
        assert json.loads(second_res["response"])["count"] == 2
        proc_ka.stdin.close()
        assert proc_ka.wait(timeout=10) == 0
    finally:
        if proc_ka.poll() is None:
            proc_ka.kill()
            proc_ka.wait()


def test_cli_one_shot_delivers_queued_answers_before_stdin_eof(tmp_path: Path) -> None:
    script = _write_fake_acp(tmp_path)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "agentnave.acp_core",
            "--",
            sys.executable,
            "-u",
            str(script),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "FAKE_ACP_CASE": "two-permissions"},
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(json.dumps({"prompt": "two perms", "cwd": str(tmp_path)}) + "\n")
        proc.stdin.flush()
        prompt_ids: list[str] = []
        result_payload: dict[str, Any] | None = None
        while line := proc.stdout.readline():
            ev = json.loads(line)
            if ev.get("type") == "agentnave_prompt":
                prompt_ids.append(ev["prompt_id"])
                if len(prompt_ids) == 2:
                    for pid in prompt_ids:
                        proc.stdin.write(
                            json.dumps(
                                {
                                    "type": "agentnave_answer",
                                    "prompt_id": pid,
                                    "decision": "allow",
                                }
                            )
                            + "\n"
                        )
                    proc.stdin.flush()
                    proc.stdin.close()
            elif ev.get("event") == "result":
                result_payload = ev["result"]
                break
        assert proc.wait(timeout=10) == 0
        assert result_payload is not None
        assert result_payload["status"] == "SUCCESS"
        assert json.loads(result_payload["response"]) == ["allow-p1", "allow-p2"]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_cli_one_shot_allow_all_survives_mid_turn_stdin_eof(tmp_path: Path) -> None:
    script = _write_fake_acp(tmp_path)
    # Delay permission request slightly so stdin EOF arrives during run_turn before permission.
    delayed_script = tmp_path / "fake_acp_delayed_perm.py"
    delayed_script.write_text(
        script.read_text(encoding="utf-8").replace(
            'if case == "permission":',
            'if case == "permission":\n            __import__("time").sleep(0.15)',
        ),
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "agentnave.acp_core",
            "--permission-mode",
            "allow_all",
            "--",
            sys.executable,
            "-u",
            str(delayed_script),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "FAKE_ACP_CASE": "permission"},
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(json.dumps({"prompt": "delayed perm", "cwd": str(tmp_path)}) + "\n")
        proc.stdin.flush()
        result_payload: dict[str, Any] | None = None
        while line := proc.stdout.readline():
            ev = json.loads(line)
            if ev.get("event") == "init":
                proc.stdin.close()
            elif ev.get("event") == "result":
                result_payload = ev["result"]
                break
        assert proc.wait(timeout=10) == 0
        assert result_payload is not None
        assert result_payload["status"] == "SUCCESS"
        assert result_payload["response"] == "perm=opt-allow"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
