"""Tests for built-in OpenCodeAdapter, GenericAcpAdapter, acp.json profiles, and SeatChoice.acp_profile.

All end-to-end runs use a fake local ACP stdio executable (zero real external CLIs).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import cast

import pytest
from fake_cli import fake_cli_launcher, write_fake_cli
from pydantic import ValidationError

from agentnave.acp_profiles import (
    DEFAULT_RESUME_METHOD,
    load_acp_profiles,
    parse_acp_profiles,
    resolve_acp_profile,
)
from agentnave.adapters import get_adapter
from agentnave.adapters.acp import GenericAcpAdapter
from agentnave.adapters.opencode import OpenCodeAdapter
from agentnave.core import InvocationManager
from agentnave.host import Host, argv_host, detect_host
from agentnave.members import PERMISSION_KEYS, PERMISSION_TIERS, apply_seat
from agentnave.models import InvocationRequest, InvocationStatus
from agentnave.orchestration_roles import CustomSeat, ReviewSeat, SeatChoice

_FAKE_ACP_SERVER = r"""
import json, os, sys

def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

def update(sid, update_type, **fields):
    send(
        method="session/update",
        params={"sessionId": sid, "update": {"sessionUpdate": update_type, **fields}},
    )

session_id = "acp-sess-42"
model = "acp-model-1"
loaded_sessions = []

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    method = msg.get("method")
    params = msg.get("params") or {}
    rid = msg.get("id")

    if method == "initialize":
        send(id=rid, result={"protocolVersion": 1, "agentInfo": {"name": "fake-acp"}})
    elif method == "session/new":
        send(
            id=rid,
            result={
                "sessionId": session_id,
                "models": {
                    "currentModelId": model,
                    "availableModels": [{"modelId": "acp-model-1"}, {"modelId": "acp-model-2"}],
                },
                "configOptions": [
                    {
                        "id": "model",
                        "category": "model",
                        "currentValue": model,
                        "options": [{"value": "acp-model-1"}, {"value": "acp-model-2"}],
                    }
                ],
            },
        )
    elif method == "session/load":
        sid = params.get("sessionId")
        loaded_sessions.append(sid)
        send(id=rid, result={"sessionId": sid})
    elif method == "session/set_config_option":
        if params.get("configId") == "model":
            model = params.get("value", model)
        send(
            id=rid,
            result={
                "configOptions": [
                    {
                        "id": "model",
                        "category": "model",
                        "currentValue": model,
                        "options": [{"value": "acp-model-1"}, {"value": "acp-model-2"}],
                    }
                ]
            },
        )
    elif method == "session/prompt":
        sid = params.get("sessionId", session_id)
        blocks = params.get("prompt") or []
        text = blocks[0].get("text", "") if blocks else ""

        if "NEED_PERMISSION" in text:
            update(sid, "tool_call", toolCallId="t1", title="run_shell", kind="execute", status="in_progress")
            send(
                id=9001,
                method="session/request_permission",
                params={
                    "sessionId": sid,
                    "toolCall": {"toolCallId": "t1", "title": "run_shell", "kind": "execute"},
                    "options": [
                        {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                        {"optionId": "reject_once", "name": "Reject once", "kind": "reject_once"},
                    ],
                },
            )
            perm_reply = json.loads(sys.stdin.readline())
            outcome = (perm_reply.get("result") or {}).get("outcome") or {}
            chosen = outcome.get("optionId", "cancelled")
            update(sid, "tool_call_update", toolCallId="t1", status="completed")
            update(sid, "agent_message_chunk", content={"type": "text", "text": f"perm={chosen}"})
        elif "FAIL_SECRET" in text:
            send(
                id=rid,
                error={"code": -32000, "message": "upstream failed with sk-ant-secret1234567890abcdef"},
            )
            continue
        else:
            env_tag = os.environ.get("FAKE_ACP_TAG", "")
            resumed = "yes" if loaded_sessions else "no"
            update(sid, "agent_thought_chunk", content={"type": "text", "text": "thinking"})
            update(
                sid,
                "agent_message_chunk",
                content={"type": "text", "text": f"ok:{model}:resumed={resumed}:tag={env_tag}"},
            )
        update(
            sid,
            "usage_update",
            usage={"inputTokens": 120, "outputTokens": 45, "totalTokens": 165, "costUSD": 0.002},
        )
        send(id=rid, result={"stopReason": "end_turn"})
"""


def test_acp_profiles_validation_and_resolution(tmp_path: Path) -> None:
    # Absent file -> None when profile_id is None, clear error when explicit.
    assert load_acp_profiles(tmp_path) is None
    assert resolve_acp_profile(None, data_dir=tmp_path) is None
    with pytest.raises(ValueError, match="acp.json"):
        resolve_acp_profile("goose", data_dir=tmp_path)

    doc_data = {
        "version": 1,
        "default_profile": "goose",
        "profiles": {
            "goose": {
                "label": "Goose ACP",
                "command": ["/usr/bin/goose", "acp"],
                "env": {"GOOSE_MODE": "auto"},
                "resume_method": "session/load",
                "models": ["claude-sonnet-4-5"],
            }
        },
    }
    (tmp_path / "acp.json").write_text(json.dumps(doc_data), encoding="utf-8")
    loaded = load_acp_profiles(tmp_path)
    assert loaded is not None
    assert loaded.default_profile == "goose"
    resolved = resolve_acp_profile(None, data_dir=tmp_path)
    assert resolved is not None and resolved.id == "goose"
    assert resolved.command == ("/usr/bin/goose", "acp")
    assert resolved.resume_method == DEFAULT_RESUME_METHOD

    # Multiple profiles without default_profile requires explicit profile.
    multi = {
        "version": 1,
        "default_profile": None,
        "profiles": {
            "alpha": {"label": "Alpha", "command": ["alpha-cli"]},
            "beta": {"label": "Beta", "command": ["beta-cli"]},
        },
    }
    (tmp_path / "acp.json").write_text(json.dumps(multi), encoding="utf-8")
    with pytest.raises(ValueError, match="default_profile"):
        resolve_acp_profile(None, data_dir=tmp_path)
    assert resolve_acp_profile("beta", data_dir=tmp_path) is not None


@pytest.mark.parametrize(
    "bad_doc",
    [
        {"version": 2, "default_profile": None, "profiles": {}},
        {"version": 1, "default_profile": "missing", "profiles": {}},
        {
            "version": 1,
            "default_profile": None,
            "profiles": {"opencode": {"label": "OC", "command": ["opencode", "acp"]}},
        },
        {
            "version": 1,
            "default_profile": None,
            "profiles": {"default": {"label": "D", "command": ["x"]}},
        },
        {
            "version": 1,
            "default_profile": None,
            "profiles": {"Bad_Id": {"label": "X", "command": ["x"]}},
        },
        {
            "version": 1,
            "default_profile": None,
            "profiles": {"ok": {"label": "X", "command": []}},
        },
        {
            "version": 1,
            "default_profile": None,
            "profiles": {"ok": {"label": "X", "command": ["x\x00y"]}},
        },
        {
            "version": 1,
            "default_profile": None,
            "profiles": {"ok": {"label": "X", "command": ["x"], "resume_method": "bad method"}},
        },
        {
            "version": 1,
            "default_profile": None,
            "profiles": {"ok": {"label": "X", "command": ["x"], "env": {"A=B": "1"}}},
        },
        {
            "version": 1,
            "default_profile": None,
            "profiles": {"ok": {"label": "X", "command": ["x"], "unknown_key": 1}},
        },
    ],
)
def test_acp_profiles_rejects_invalid_documents(bad_doc: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        parse_acp_profiles(bad_doc)


def test_seat_choice_acp_profile_validation_and_apply_seat() -> None:
    # Non-acp provider rejects acp_profile.
    with pytest.raises(ValidationError, match="acp_profile"):
        SeatChoice(provider="opencode", model="ollama/llama3:8b", acp_profile="goose")

    # Reserved profile id rejected.
    with pytest.raises(ValidationError):
        SeatChoice(provider="acp", model="ollama/llama3:8b", acp_profile="opencode")

    # Non-acp seat omits acp_profile when serialized (zero change to existing seats).
    plain = SeatChoice(provider="opencode", model="anthropic/claude-sonnet-4-5")
    assert "acp_profile" not in plain.model_dump()

    # Valid acp seat carries acp_profile and preserves colon/slash model names cleanly.
    acp_choice = SeatChoice(provider="acp", model="ollama/llama3:8b", acp_profile="goose")
    assert acp_choice.model_dump()["acp_profile"] == "goose"

    # apply_seat converts SeatChoice.acp_profile into provider_options["profile"].
    seat = ReviewSeat(provider="acp", model="ollama/llama3:8b", acp_profile="goose")
    options, applied = apply_seat(seat, "acp", {})
    assert options == {"model": "ollama/llama3:8b", "profile": "goose"}
    assert "profile" in applied

    # Explicit profile wins over seat's acp_profile.
    explicit, _ = apply_seat(seat, "acp", {"profile": "other"})
    assert explicit["profile"] == "other"

    # CustomSeat propagates acp_profile through review_seat().
    card = CustomSeat(
        id="c-acp",
        kind="custom",
        role="ACP 助手",
        description="运行自定义 ACP CLI",
        difficulty="easy",
        provider="acp",
        model="ollama/llama3:8b",
        acp_profile="goose",
    )
    assert card.review_seat().acp_profile == "goose"


def test_permission_tiers_and_host_detection_for_opencode_and_acp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert PERMISSION_TIERS["opencode"] == {
        "auto": {"permission_mode": "ask"},
        "full": {"permission_mode": "allow_all"},
    }
    assert PERMISSION_TIERS["acp"] == {
        "auto": {"permission_mode": "ask"},
        "full": {"permission_mode": "allow_all"},
    }
    assert PERMISSION_KEYS["opencode"] == frozenset({"permission_mode"})
    assert PERMISSION_KEYS["acp"] == frozenset({"permission_mode"})

    assert argv_host(["/opt/homebrew/bin/opencode"]) == "opencode"
    assert argv_host(["/Applications/OpenCode.app/Contents/MacOS/OpenCode"]) == "opencode"
    monkeypatch.setenv("AGENTNAVE_HOST", "opencode")
    assert detect_host() == Host("opencode", "env")


def test_opencode_and_acp_clean_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    for provider in ("opencode", "acp"):
        adapter = get_adapter(provider)
        cmd = adapter.prepare(InvocationRequest(provider, "HELLO_CLEAN", tmp_path))
        assert dict(cmd.extra_env) == {}
        assert "--permission-mode" not in cmd.argv
        assert "--model" not in cmd.argv
        assert cmd.stdin is not None
        payload = cast(dict[str, object], json.loads(cmd.stdin.decode("utf-8")))
        assert payload["prompt"] == "HELLO_CLEAN"
        assert payload.get("model") is None
        assert payload.get("effort") is None
        if provider == "opencode":
            assert cmd.argv[-1] == "acp"


@pytest.mark.asyncio
async def test_opencode_e2e_fake_acp_permission_usage_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_exe = fake_cli_launcher(write_fake_cli(fake_bin, "opencode", _FAKE_ACP_SERVER))

    def _fake_exe(_self: OpenCodeAdapter) -> str:
        return str(fake_exe)

    monkeypatch.setattr(OpenCodeAdapter, "executable_path", _fake_exe)

    manager = InvocationManager()
    try:
        # 1) Turn with permission request -> answer_prompt -> usage -> session_id
        inv_id = manager.start(
            InvocationRequest(
                "opencode",
                "NEED_PERMISSION",
                tmp_path,
                provider_options={"permission_mode": "ask"},
            )
        )
        prompt = None
        for _ in range(100):
            prompts = manager.pending_prompts(inv_id)
            if prompts:
                prompt = prompts[0]
                break
            await asyncio.sleep(0.05)
        assert prompt is not None
        await manager.answer_prompt(inv_id, prompt.prompt_id, decision="allow")
        result = await manager.wait(inv_id, 10)
        assert result is not None
        assert result.status is InvocationStatus.SUCCEEDED
        assert result.output == "perm=allow_once"
        assert result.session_id == "acp-sess-42"
        assert result.usage is not None
        assert result.usage.input_tokens == 120
        assert result.usage.output_tokens == 45
        assert result.usage.total_tokens == 165

        # 2) Cold resume via session/load + model selection
        inv_id2 = manager.start(
            InvocationRequest(
                "opencode",
                "FOLLOW_UP",
                tmp_path,
                session_id=result.session_id,
                provider_options={"model": "acp-model-2", "permission_mode": "allow_all"},
            )
        )
        result2 = await manager.wait(inv_id2, 10)
        assert result2 is not None
        assert result2.status is InvocationStatus.SUCCEEDED
        assert result2.output == "ok:acp-model-2:resumed=yes:tag="
        assert result2.session_id == "acp-sess-42"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_generic_acp_e2e_profile_env_and_secret_masking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_exe = fake_cli_launcher(write_fake_cli(fake_bin, "my-acp", _FAKE_ACP_SERVER))
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "acp.json").write_text(
        json.dumps(
            {
                "version": 1,
                "default_profile": "custom-one",
                "profiles": {
                    "custom-one": {
                        "label": "Custom One",
                        "command": [str(fake_exe)],
                        "env": {"FAKE_ACP_TAG": "from-profile"},
                        "resume_method": "session/load",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert GenericAcpAdapter().is_installed() is True

    manager = InvocationManager()
    try:
        inv_id = manager.start(
            InvocationRequest(
                "acp",
                "RUN_PROFILE",
                tmp_path,
                provider_options={"profile": "custom-one", "permission_mode": "allow_all"},
            )
        )
        res = await manager.wait(inv_id, 10)
        assert res is not None
        assert res.status is InvocationStatus.SUCCEEDED
        assert res.output == "ok:acp-model-1:resumed=no:tag=from-profile"

        # Secret masking on error path
        inv_err = manager.start(
            InvocationRequest(
                "acp",
                "FAIL_SECRET",
                tmp_path,
                provider_options={"profile": "custom-one"},
            )
        )
        res_err = await manager.wait(inv_err, 10)
        assert res_err is not None
        assert res_err.status is InvocationStatus.FAILED
        assert res_err.error is not None
        assert "sk-ant-secret1234567890abcdef" not in res_err.error.message
    finally:
        await manager.shutdown()


def test_tilde_executable_expands_and_surrogate_and_symlink_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    home = tmp_path / "fake-home"
    home_bin = home / "bin"
    home_bin.mkdir(parents=True)
    exe = fake_cli_launcher(write_fake_cli(home_bin, "tilde-acp", _FAKE_ACP_SERVER))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    rel_home = f"~/bin/{exe.name}"
    (tmp_path / "acp.json").write_text(
        json.dumps(
            {
                "version": 1,
                "default_profile": "tilde",
                "profiles": {"tilde": {"label": "Tilde", "command": [rel_home, "acp"]}},
            }
        ),
        encoding="utf-8",
    )
    cmd = GenericAcpAdapter().prepare(InvocationRequest("acp", "hi", tmp_path))
    assert not any(arg.startswith("~/") for arg in cmd.argv)
    assert str(exe.resolve()) in cmd.argv or str(exe) in cmd.argv

    # Isolated UTF-16 surrogate rejected (parity with Rust UTF-8 JSON parser).
    with pytest.raises(ValueError):
        parse_acp_profiles(
            {
                "version": 1,
                "default_profile": None,
                "profiles": {
                    "bad": {"label": "Bad", "command": ["x"], "env": {"K": "\ud800"}},
                },
            }
        )

    # Symlink acp.json rejected on POSIX.
    if sys.platform != "win32":
        sym_dir = tmp_path / "sym-data"
        sym_dir.mkdir()
        (sym_dir / "acp.json").symlink_to(tmp_path / "acp.json")
        with pytest.raises(ValueError, match="symbolic link"):
            load_acp_profiles(sym_dir)


def test_parse_prepared_scrubs_custom_profile_env_secrets(tmp_path: Path) -> None:
    from agentnave.adapters.base import PreparedCommand

    adapter = GenericAcpAdapter()
    prepared = PreparedCommand(
        argv=("acp",),
        cwd=tmp_path,
        extra_env={"CUSTOM_PASS": "super-secret-value-999"},
    )
    stdout = (
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "s1",
                    "status": "SUCCESS",
                    "response": "leaked super-secret-value-999 here",
                },
            }
        )
        + "\n"
    ).encode()
    parsed = adapter.parse_prepared(prepared, 0, stdout, b"")
    assert "super-secret-value-999" not in parsed.output
    assert "[REDACTED]" in parsed.output


def test_deny_all_rejects_interaction_permission_request() -> None:
    from agentnave.acp_core.prompts import Prompts

    sent: list[dict[str, object]] = []

    class _FakeConn:
        def send(self, **msg: object) -> None:
            sent.append(dict(msg))

        def reject(self, _msg: object) -> None:
            pass

    prompts = Prompts(_FakeConn(), lambda _e: None, permission_policy="deny_all")  # type: ignore[arg-type]
    prompts.ask(
        {
            "id": 77,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"toolCallId": "interaction_1", "title": "Approve?"},
                "options": [
                    {"optionId": "allow_once", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
                ],
            },
        },
        "s1",
        "shell",
        None,
    )
    assert not prompts.pending
    assert sent and sent[0]["id"] == 77
    result = cast(dict[str, object], sent[0]["result"])
    outcome = cast(dict[str, object], result["outcome"])
    assert outcome.get("optionId") == "reject_once"


def test_resume_history_and_retired_promotion_preserve_acp_profile(tmp_path: Path) -> None:
    from agentnave.host import Host
    from agentnave.retired_providers import _seat  # pyright: ignore[reportPrivateUsage]
    from agentnave.store import TaskRecord
    from agentnave.task_start import StartArguments

    task = TaskRecord(
        id="t1",
        provider="acp",
        model="m1",
        acp_profile="private",
        cwd=str(tmp_path),
        prompt="hi",
        time="2027-01-01T00:00:00Z",
    )
    args = StartArguments(provider=None, cwd=None, role=None, seat=None, access="read")
    args.inherit(task)
    opts = args.apply_history({"model": "m2"}, None, Host(name="claude"))
    assert opts["profile"] == "private"

    promoted = cast(
        dict[str, object],
        _seat(
            {
                "provider": "devin",
                "model": "old",
                "fallbacks": [{"provider": "acp", "model": "m1", "acp_profile": "private"}],
            }
        ),
    )
    assert promoted["provider"] == "acp"
    assert promoted["acp_profile"] == "private"


def test_parse_prepared_preserves_normal_env_and_scrubs_multiline_secret(tmp_path: Path) -> None:
    from agentnave.adapters.base import PreparedCommand

    adapter = GenericAcpAdapter()
    prepared = PreparedCommand(
        argv=("acp",),
        cwd=tmp_path,
        extra_env={
            "DEBUG": "true",
            "LOG_LEVEL": "info",
            "CUSTOM_SECRET": "abc-12345\ndef-67890",
        },
    )
    stdout = (
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "s1",
                    "status": "FAILED",
                    "response": "Set enabled=true; log info level",
                    "error": "failed with abc-12345 def-67890",
                },
            }
        )
        + "\n"
    ).encode()
    parsed = adapter.parse_prepared(prepared, 1, stdout, b"")
    assert parsed.output == "Set enabled=true; log info level"
    assert parsed.error_message is not None
    assert "abc-12345" not in parsed.error_message
    assert "[REDACTED]" in parsed.error_message


def test_specialist_resume_rejects_removed_acp_profile() -> None:
    from agentnave.bot_seats import check_session_seat
    from agentnave.bots import BotConfig

    bot = BotConfig(
        id="acp-bot",
        description="desc",
        provider="acp",
        acp_profile="new",
        model="m1",
    )
    assert check_session_seat(bot, "acp", None, "new").acp_profile == "new"
    with pytest.raises(ValueError, match="not in the seat"):
        check_session_seat(bot, "acp", None, "old")


def test_short_private_secrets_masked_in_live_progress_and_timeline() -> None:
    from agentnave.core import _extract_private_secrets  # pyright: ignore[reportPrivateUsage]
    from agentnave.native_prompts import mask_values, secret_forms

    secrets = _extract_private_secrets(
        {
            "DB_PASS": "a1b2c3",
            "SESSION_COOKIE": "s4t5u6",
            "BEARER": "abcdefg",
            "PRIVATE": "abcdefgh",
            "DEBUG": "true",
            "LOG_LEVEL": "info",
            "FAKE_ACP_TAG": "from-profile",
        }
    )
    assert set(secrets) == {"a1b2c3", "s4t5u6", "abcdefg", "abcdefgh"}
    sample = (
        "db=a1b2c3 cookie=s4t5u6 auth=abcdefg priv=abcdefgh debug=true level=info tag=from-profile"
    )
    masked = mask_values(sample, secrets)
    assert (
        masked == "db=**** cookie=**** auth=**** priv=**** debug=true level=info tag=from-profile"
    )
    forms = set(secret_forms(secrets))
    assert {"a1b2c3", "s4t5u6", "abcdefg", "abcdefgh"}.issubset(forms)

    # Long permission prompt full attachment text (>9100 chars) must also scrub private_secrets.
    from agentnave.native_prompts import prompt_from_event

    long_input = ("x" * 9100) + " db=a1b2c3 cookie=s4t5u6 auth=abcdefg priv=abcdefgh keep=info"
    prompt = prompt_from_event(
        {
            "type": "agentnave_prompt",
            "prompt_id": "0" * 32,
            "kind": "permission",
            "tool_name": "shell",
            "tool_input": long_input,
        }
    )
    assert prompt is not None
    prompt.scrub_secrets(secrets)
    assert "a1b2c3" not in prompt.full_input
    assert "s4t5u6" not in prompt.full_input
    assert "abcdefg" not in prompt.full_input
    assert "abcdefgh" not in prompt.full_input
    assert "keep=info" in prompt.full_input
    prompt.input_saved("/tmp/prompt-full.txt")
    trunc = prompt.payload().get("tool_input_truncated")
    assert trunc is not None
    assert "attachment_chars" not in trunc
    assert "Read all of attachment_path" in trunc.get("note", "")

    # Pre-cut (>200k) prompt keeps unavailable truncation marker after scrubbing.
    pre_cut = prompt_from_event(
        {
            "type": "agentnave_prompt",
            "prompt_id": "1" * 32,
            "kind": "permission",
            "tool_name": "shell",
            "tool_input": long_input,
            "tool_input_chars": 250_000,
        }
    )
    assert pre_cut is not None
    pre_cut.scrub_secrets(secrets)
    pre_cut.input_saved("/tmp/prompt-cut.txt")
    pre_trunc = pre_cut.payload().get("tool_input_truncated")
    assert pre_trunc is not None
    assert pre_trunc.get("total_chars") == 250_000
    assert "attachment_chars" in pre_trunc
    assert "full text is unavailable" in pre_trunc.get("note", "")


def test_swarm_non_random_acp_resume_keeps_profile_and_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from agentnave import swarm_seats
    from agentnave.collab.sidecar import SwarmSpec
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager
    from agentnave.host import Host
    from agentnave.store import TaskRecord

    (tmp_path / "acp.json").write_text(
        json.dumps(
            {
                "version": 1,
                "default_profile": "alpha",
                "profiles": {
                    "alpha": {"label": "Alpha", "command": [sys.executable, "-c", "print(1)"]},
                    "beta": {"label": "Beta", "command": [sys.executable, "-c", "print(2)"]},
                },
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": [
                    {
                        "id": "code",
                        "kind": "custom",
                        "role": "Developer",
                        "description": "Coding seat",
                        "difficulty": "medium",
                        "provider": "acp",
                        "model": "model-a",
                        "acp_profile": "alpha",
                        "fallbacks": [
                            {"provider": "acp", "model": "model-b", "acp_profile": "beta"}
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": "split"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))

    convs = Conversations(InvocationManager(), tmp_path)
    task = TaskRecord(
        id="t-swarm-acp",
        provider="acp",
        model="model-b",
        acp_profile="beta",
        seat="code",
        role="Developer",
        cwd=str(tmp_path),
        prompt="first",
        session_id="sess-beta-1",
        time="2027-01-01T00:00:00Z",
    )

    def _fake_group_session(_c: object, _s: object, _sid: object) -> TaskRecord:
        return task

    monkeypatch.setattr(swarm_seats, "group_session", _fake_group_session)

    spec = SwarmSpec(
        depth=1,
        root_invocation_id="root-1",
        group_conversation_id="grp-1",
        allowed_access="write",
        cwd_boundary=tmp_path,
        isolated=False,
        host=Host(name="claude"),
    )
    req = swarm_seats.Dispatch.model_validate(
        {"prompt": "continue", "access": "read", "session_id": "sess-beta-1"}
    )
    target = swarm_seats.resolve_target(convs, spec, req)
    assert target.provider == "acp"
    assert target.options.get("profile") == "beta"
    assert target.options.get("model") == "model-b"

    # Implicit default ACP profile in a review slot must also resume after default resolution.
    from agentnave.orchestration_roles import ReviewSeat

    review_seat = ReviewSeat(provider="acp", model="model-a", acp_profile=None)
    review_task = TaskRecord(
        id="t-review-acp",
        provider="acp",
        model="model-a",
        acp_profile="alpha",
        seat="review-verify",
        role="Reviewer",
        cwd=str(tmp_path),
        prompt="review",
        session_id="sess-rev-1",
        time="2027-01-01T00:00:00Z",
    )
    resumed_seat, fb = swarm_seats._resumed_reviewer(review_seat, review_task)  # pyright: ignore[reportPrivateUsage]
    assert resumed_seat.provider == "acp"
    assert resumed_seat.model == "model-a"
    assert fb is None
