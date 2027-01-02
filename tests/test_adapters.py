from __future__ import annotations

import json
import os
import stat
import sys
import uuid
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from agentnave.adapters import base, codex, get_adapter
from agentnave.adapters import deepseek as deepseek_adapter
from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.adapters.claude import ClaudeAdapter
from agentnave.adapters.codebuddy import CodeBuddyAdapter
from agentnave.adapters.codex import CodexAdapter
from agentnave.adapters.deepseek import DeepSeekAdapter
from agentnave.adapters.grok import GrokAdapter
from agentnave.adapters.pi import PiAdapter
from agentnave.members import validate_provider_options
from agentnave.models import InvocationRequest, InvocationStatus, ProviderOption
from agentnave.native_sessions import assistant_model
from agentnave.processes import provider_environment


@pytest.mark.parametrize("name", ["codex", "pi", "claude", "antigravity"])
def test_ack_is_not_an_assistant_reply_or_a_second_history_entry(name: str) -> None:
    adapter = get_adapter(name)
    ack: dict[str, object] = {"type": "agentnave_steer_ack", "steer_id": "s", "status": "accepted"}
    assert adapter.steer_ack_event(ack) is not None
    assert not list(adapter.timeline(ack, adapter.activity(ack)))


def test_claude_init_is_only_a_live_main_session_model() -> None:
    init: dict[str, object] = {
        "type": "system",
        "subtype": "init",
        "session_id": "session",
        "model": "claude-live",
    }
    adapter = ClaudeAdapter()
    assert adapter.event_model(init) == "claude-live"
    assert assistant_model(init) is None  # Transcript lookups use responses only.
    assert CodeBuddyAdapter().event_model(init) is None
    assert adapter.event_model({**init, "parent_tool_use_id": "child"}) is None
    assert adapter.event_model({**init, "isSidechain": True}) is None
    assert adapter.event_model({**init, "session_id": " "}) is None
    assert adapter.event_model({**init, "subtype": "status"}) is None
    for model in ("unknown", "<synthetic>", "", "\nsecret", None, 42):
        assert adapter.event_model({**init, "model": model}) is None
        assert CodexAdapter().event_model({"type": "thread.started", "model": model}) is None


def test_native_models_do_not_attribute_child_or_usage_models_to_main_assistant() -> None:
    assistant: dict[str, object] = {"type": "assistant", "message": {"model": "main"}}
    assert ClaudeAdapter().event_model(assistant) == "main"
    assert CodeBuddyAdapter().event_model(assistant) == "main"
    assert ClaudeAdapter().event_model({**assistant, "parent_tool_use_id": "child"}) is None
    for model in ("unknown", "<synthetic>", "", "\nsecret"):
        assert (
            ClaudeAdapter().event_model({"type": "assistant", "message": {"model": model}}) is None
        )
    assert ClaudeAdapter().event_model({"type": "result", "modelUsage": {"child": {}}}) is None
    grok_end: dict[str, object] = {"type": "end", "modelUsage": {"grok-4.7-build": {}}}
    assert GrokAdapter().event_model(grok_end) == "grok-4.7-build"
    assert GrokAdapter().event_model({"type": "end", "modelUsage": {"a": {}, "b": {}}}) is None
    assert (
        ClaudeAdapter().event_model({"type": "system", "subtype": "init", "model": "selected"})
        is None
    )
    assert (
        PiAdapter().event_model(
            {
                "type": "message_end",
                "message": {"role": "assistant", "model": "requested", "responseModel": "served"},
            },
        )
        == "served"
    )
    assert (
        PiAdapter().event_model(
            {"type": "message_end", "message": {"role": "toolResult", "model": "tool-model"}}
        )
        is None
    )


@pytest.fixture(autouse=True)
def no_installed_providers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Argv assertions use bare names; keep real CLIs on this machine out of resolution.
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))
    # prepare() can read dsh's profile; hiding PATH alone still finds its desktop bundle.
    monkeypatch.setattr(deepseek_adapter, "_bundled_paths", lambda: ())


@pytest.mark.parametrize(
    ("provider", "event", "code"),
    [
        ("claude", {"type": "system", "subtype": "api_retry", "error": "overloaded_error"}, None),
        (
            "claude",
            {"type": "system", "subtype": "api_retry", "error": "authentication_failed"},
            "authentication_failed",
        ),
        (
            "claude",
            {
                "type": "user",
                "message": {
                    "content": [{"type": "tool_result", "is_error": True, "content": "test failed"}]
                },
            },
            None,
        ),
        (
            "codebuddy",
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "Error: Permission to use Bash has been denied because this tool requires approval but permission prompts are not available in non-interactive mode.",
                                }
                            ],
                        }
                    ]
                },
            },
            None,  # the CLI recovers with another tool, so a denied call does not wake the boss
        ),
        ("codex", {"type": "turn.failed", "error": {"message": "secret"}}, "provider_failed"),
        (
            "codex",
            {
                "type": "error",
                "message": "Reconnecting... 2/5 (unexpected status 401 Unauthorized: Missing bearer "
                "or basic authentication in header, url: wss://api.openai.com/v1/responses)",
            },
            None,  # the HTTPS fallback may still succeed, so a retry is never a blocker
        ),
        ("grok", {"type": "error", "message": "secret"}, "provider_failed"),
        ("deepseek", {"type": "error", "message": "secret"}, "provider_failed"),
        ("deepseek", {"type": "tool_result", "callId": "c1", "status": "error"}, None),
        ("antigravity", {"event": "result", "result": {"status": "WAITING"}}, "provider_blocked"),
        ("antigravity", {"event": "result", "result": {"status": "ERROR"}}, None),
    ],
)
def test_execution_blockers_are_distinct_from_recoverable_tool_errors(
    provider: str, event: dict[str, object], code: str | None
) -> None:
    activity = get_adapter(provider).activity(event)
    assert activity is not None
    assert activity.blocking_error == code
    assert activity.public_output is None


# agy uses a warm ACP connection for full-access turns (ADR-0141).
AGY_YOLO: dict[str, str | int | float | bool] = {"dangerously_skip_permissions": True}


def request(
    tmp_path: Path,
    provider: str,
    *,
    session_id: str | None = None,
    provider_options: dict[str, str | int | float | bool] | None = None,
) -> InvocationRequest:
    return InvocationRequest(
        provider=provider,
        prompt="do the task",
        cwd=tmp_path,
        session_id=session_id,
        provider_options=provider_options or {},
    )


@pytest.mark.claude_tui
def test_claude_adapter_only_passes_transport_and_explicit_options(tmp_path: Path) -> None:
    prepared = ClaudeAdapter().prepare(
        request(
            tmp_path,
            "claude",
            session_id="session-1",
            provider_options={"model": "sonnet", "effort": "high"},
        )
    )

    assert prepared.argv == (
        sys.executable,
        "-I",
        "-m",
        "agentnave.claude_tui",
        "run",
        "--claude",
        "claude",
        "--resume",
        "session-1",
        "--",
        "--model",
        "sonnet",
        "--effort",
        "high",
    )
    assert prepared.stdin == b'{"prompt": "do the task"}\n'


def test_claude_adapter_preserves_result_and_session() -> None:
    payload = {
        "type": "result",
        "result": "finished",
        "session_id": "session-2",
        "usage": {"input_tokens": 12},
        "num_turns": 2,
        "total_cost_usd": 0.02,
        "is_error": False,
    }
    result = ClaudeAdapter().parse(0, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.SUCCEEDED
    assert result.output == "finished"
    assert result.session_id == "session-2"


def test_codebuddy_adapter_only_passes_transport_and_explicit_options(tmp_path: Path) -> None:
    prepared = CodeBuddyAdapter().prepare(
        request(
            tmp_path,
            "codebuddy",
            session_id="session-3",
            provider_options={"model": "hy3", "effort": "high"},
        )
    )

    assert prepared.argv == (
        "codebuddy",
        "--print",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--resume=session-3",
        "--model",
        "hy3",
        "--effort",
        "high",
    )
    assert prepared.stdin is not None and prepared.keep_stdin_open and not prepared.keep_alive
    assert json.loads(prepared.stdin) == {
        "type": "user",
        "message": {"role": "user", "content": [{"type": "text", "text": "do the task"}]},
    }


def test_codebuddy_adapter_parses_documented_result_contract() -> None:
    payload: dict[str, object] = {
        "type": "result",
        "subtype": "success",
        "result": "finished",
        "session_id": "session-4",
        "num_turns": 3,
        "total_cost_usd": 0.03,
        "is_error": False,
        "permission_denials": [],
    }

    result = CodeBuddyAdapter().parse(0, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.SUCCEEDED
    assert result.output == "finished"
    assert result.session_id == "session-4"


def test_codebuddy_permission_denials_block_only_a_failed_run() -> None:
    payload = {
        "type": "result",
        "subtype": "success",
        "result": "done another way",
        "session_id": "session-5",
        "is_error": False,
        "permission_denials": [{"tool": "Bash"}],
    }

    succeeded = CodeBuddyAdapter().parse(0, json.dumps(payload).encode(), b"")
    failed = CodeBuddyAdapter().parse(1, json.dumps({**payload, "is_error": True}).encode(), b"")

    assert succeeded.status is InvocationStatus.SUCCEEDED
    assert succeeded.output == "done another way"
    assert failed.status is InvocationStatus.BLOCKED
    assert failed.error_message == "codebuddy requires permission for one or more tool calls"


def test_codebuddy_authentication_failure_is_blocked() -> None:
    payload = {
        "type": "result",
        "subtype": "error_during_execution",
        "is_error": True,
        "errors": ["Authentication failed. Please use /login command to sign in to your account"],
    }

    result = CodeBuddyAdapter().parse(1, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.BLOCKED


def test_codex_adapter_passes_only_transport_and_explicit_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex, "_WINDOWS_DESKTOP_CODEX_PATHS", ())
    prepared = CodexAdapter().prepare(
        request(
            tmp_path,
            "codex",
            session_id="0199a213-81c0-7800-8aa1-bbab2a035a53",
            provider_options={
                "model": "gpt-5.6-sol",
                "effort": "high",
                "sandbox": "workspace-write",
                "skip_git_repo_check": True,
            },
        )
    )

    # Permissions resolve from config: a one-off app-server, given only the caller's sandbox.
    assert _bridged(prepared) == "config" and not prepared.keep_alive
    assert prepared.unkept is None
    assert _bridge_flags(prepared) == [
        ("--permissions", "config"),
        ("--sandbox", "workspace-write"),
        ("--turn-option", "model"),
        ("--turn-option", "effort"),
    ]
    assert _app_server(prepared) == (
        "codex",
        "app-server",
        "--config",
        'sandbox_mode="workspace-write"',
    )
    assert prepared.stdin is not None
    assert json.loads(prepared.stdin) == {
        "session_id": "0199a213-81c0-7800-8aa1-bbab2a035a53",
        "cwd": str(tmp_path),
        "prompt": "do the task",
        "model": "gpt-5.6-sol",
        "effort": "high",
    }


def test_codex_adapter_passes_the_spelling_codex_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway catalog spells OpenAI models `codex/X`, Codex's own cache `X`: one model."""
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex, "_WINDOWS_DESKTOP_CODEX_PATHS", ())
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setattr(codex, "model_list_home", lambda cwd: home)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]

    def sent(model: str) -> object:
        prepared = CodexAdapter().prepare(
            request(tmp_path, "codex", provider_options={"model": model})
        )
        assert prepared.stdin is not None
        return json.loads(prepared.stdin)["model"]

    def listing(path: Path, *slugs: str) -> None:
        path.write_text(json.dumps({"models": [{"slug": slug} for slug in slugs]}))

    # Nothing readable: the saved name goes as is.
    assert sent("gpt-6.2-sol") == "gpt-6.2-sol"
    assert sent("codex/gpt-6.2-sol") == "codex/gpt-6.2-sol"
    # Codex's own cache lists bare names.
    listing(home / "models_cache.json", "gpt-6.2-sol")
    assert sent("codex/gpt-6.2-sol") == "gpt-6.2-sol"
    assert sent("gpt-6.2-sol") == "gpt-6.2-sol"
    # A catalog config.toml names wins over the cache, relative to CODEX_HOME.
    (home / "config.toml").write_text('model_catalog_json = "gateway.json"\n')
    listing(home / "gateway.json", "codex/gpt-6.2-sol", "trae-cn/deepseek-v4", "google/gemini")
    assert sent("gpt-6.2-sol") == "codex/gpt-6.2-sol"
    assert sent("codex/gpt-6.2-sol") == "codex/gpt-6.2-sol"
    # Other routes are other models, and a name listed under no spelling stays.
    assert sent("deepseek-v4") == "deepseek-v4"
    assert sent("gemini") == "gemini"
    assert sent("codex/trae-cn/deepseek-v4") == "codex/trae-cn/deepseek-v4"
    assert sent("gpt-9") == "gpt-9"
    # An unreadable catalog falls back to the cache; a corrupt list leaves the name alone.
    (home / "gateway.json").unlink()
    assert sent("codex/gpt-6.2-sol") == "gpt-6.2-sol"
    (home / "models_cache.json").write_text("{broken")
    assert sent("codex/gpt-6.2-sol") == "codex/gpt-6.2-sol"


@pytest.mark.parametrize("legacy_git_check", [None, False, True])
def test_codex_adapter_does_not_supply_model_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy_git_check: bool | None
) -> None:
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex, "_WINDOWS_DESKTOP_CODEX_PATHS", ())
    prepared = CodexAdapter().prepare(
        request(
            tmp_path,
            "codex",
            provider_options=(
                {} if legacy_git_check is None else {"skip_git_repo_check": legacy_git_check}
            ),
        )
    )

    assert _bridge_flags(prepared) == [("--permissions", "config")]
    assert _app_server(prepared) == ("codex", "app-server")


@pytest.mark.skipif(os.name == "nt", reason="macOS bundle selection uses POSIX executability")
def test_codex_adapter_prefers_executable_desktop_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex.sys, "platform", "darwin")
    unavailable = tmp_path / "unavailable"
    unavailable.write_text("not executable")
    desktop = tmp_path / "desktop codex"
    desktop.write_text("#!/bin/sh\n")
    desktop.chmod(0o755)
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", (str(unavailable), str(desktop)))

    prepared = CodexAdapter().prepare(request(tmp_path, "codex", session_id="session-1"))
    assert _app_server(prepared) == (str(desktop), "app-server")
    assert CodexAdapter().is_installed()

    desktop.unlink()
    assert _app_server(CodexAdapter().prepare(request(tmp_path, "codex")))[0] == "codex"
    assert not CodexAdapter().is_installed()


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable fixtures")
def test_codex_source_selects_only_requested_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex.sys, "platform", "darwin")
    desktop = _fake_executable(tmp_path / "Codex.app" / "Contents" / "Resources", "codex")
    standalone = _fake_executable(tmp_path / "bin", "codex")
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", (str(desktop),))
    monkeypatch.setenv("PATH", str(desktop.parent) + os.pathsep + str(standalone.parent))
    monkeypatch.setattr(base, "PROVIDER_BIN_DIRS", ())
    source = None
    monkeypatch.setattr(codex, "_source", lambda: source)

    adapter = CodexAdapter()
    assert _app_server(adapter.prepare(request(tmp_path, "codex")))[0] == str(desktop)
    source = "standalone"
    assert _app_server(adapter.prepare(request(tmp_path, "codex")))[0] == str(standalone)
    source = "desktop"
    assert _app_server(adapter.prepare(request(tmp_path, "codex")))[0] == str(desktop)

    desktop.unlink()
    with pytest.raises(FileNotFoundError, match="Selected Codex desktop CLI is unavailable"):
        adapter.prepare(request(tmp_path, "codex"))
    source = "standalone"
    standalone.unlink()
    with pytest.raises(FileNotFoundError, match="Selected Codex standalone CLI is unavailable"):
        adapter.prepare(request(tmp_path, "codex"))


def test_codex_adapter_uses_path_outside_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex.sys, "platform", "linux")
    desktop = tmp_path / "desktop-codex"
    desktop.write_text("#!/bin/sh\n")
    desktop.chmod(0o755)
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", (str(desktop),))

    assert _app_server(CodexAdapter().prepare(request(tmp_path, "codex")))[0] == "codex"


def _fake_executable(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps resolving bare names")
def test_provider_executable_prefers_path_then_common_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(base, "PROVIDER_BIN_DIRS", ("~/.local/bin", "~/.grok/bin"))
    monkeypatch.setattr(codex.sys, "platform", "linux")

    assert GrokAdapter().prepare(request(tmp_path, "grok")).argv[0] == "grok"
    assert not GrokAdapter().is_installed()
    later = _fake_executable(home / ".grok" / "bin", "grok")
    assert GrokAdapter().prepare(request(tmp_path, "grok")).argv[0] == str(later)
    assert GrokAdapter().is_installed()
    earlier = _fake_executable(home / ".local" / "bin", "grok")
    assert GrokAdapter().prepare(request(tmp_path, "grok")).argv[0] == str(earlier)
    on_path = _fake_executable(tmp_path / "path-bin", "grok")
    monkeypatch.setenv("PATH", str(on_path.parent))
    assert GrokAdapter().prepare(request(tmp_path, "grok")).argv[0] == str(on_path)

    common_codex = _fake_executable(home / ".local" / "bin", "codex")
    assert _app_server(CodexAdapter().prepare(request(tmp_path, "codex")))[0] == str(common_codex)
    monkeypatch.setattr(codex.sys, "platform", "darwin")
    desktop = _fake_executable(tmp_path / "desktop", "codex")
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", (str(desktop),))
    assert _app_server(CodexAdapter().prepare(request(tmp_path, "codex")))[0] == str(desktop)


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps the inherited environment")
def test_provider_environment_orders_executable_inherited_then_common_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    common = tmp_path / "common"
    common.mkdir()
    monkeypatch.setattr(base, "PROVIDER_BIN_DIRS", (str(common), str(tmp_path / "absent")))
    monkeypatch.setenv("PATH", os.pathsep.join(("/usr/bin", "/bin", "/usr/bin")))
    executable = tmp_path / "cli" / "grok"

    env = provider_environment((str(executable), "--help"))

    assert env["PATH"].split(os.pathsep) == [
        str(executable.parent),
        "/usr/bin",
        "/bin",
        str(common),
    ]
    assert os.environ["PATH"] == os.pathsep.join(("/usr/bin", "/bin", "/usr/bin"))


def test_provider_environment_keeps_manager_chat_identity_private(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTNAVE_HOST_SESSION_ID", "private-manager-chat")
    monkeypatch.setenv("AGENTNAVE_HOST_APP", "codex@private-account")
    monkeypatch.setenv("AGENTNAVE_HOST", "antigravity")
    monkeypatch.setenv("AGENTNAVE_EXCLUDED_PROVIDERS", "codex")
    monkeypatch.setenv("AGENTNAVE_MANAGER_SESSION", "a" * 32)
    monkeypatch.setenv("AGENTNAVE_MANAGER_STARTED_AT", "2026-11-16T00:00:00+00:00")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "boss-claude-chat")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "boss-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "user-key")
    provider_keys = set(provider_environment(("claude",)))
    assert (
        not {
            "AGENTNAVE_HOST_SESSION_ID",
            "AGENTNAVE_HOST_APP",
            "AGENTNAVE_HOST",
            "AGENTNAVE_EXCLUDED_PROVIDERS",
            "AGENTNAVE_MANAGER_SESSION",
            "AGENTNAVE_MANAGER_STARTED_AT",
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_CODE_OAUTH_TOKEN",
        }
        & provider_keys
    )
    assert "ANTHROPIC_API_KEY" in provider_keys
    assert os.environ["AGENTNAVE_HOST_SESSION_ID"] == "private-manager-chat"


def test_provider_environment_drops_only_what_t3_injected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t3_home = tmp_path / "t3"
    for name in (
        "ANTIGRAVITY_APP_DATA_DIR",
        "AGY_ACP_FORCE_FILE_STORAGE",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("T3CODE_HOME", str(t3_home))
    monkeypatch.setenv("SSH_CONNECTION", "127.0.0.1 0 127.0.0.1 0")
    monkeypatch.setenv("BROWSER", "/bin/sh -c 'echo __T3_ANTIGRAVITY_AUTH_URL__ $1'")
    monkeypatch.setenv("GEMINI_HOME", str(t3_home / "userdata/providers/antigravity/p1"))
    monkeypatch.setenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "1")
    env = provider_environment(("agy",))
    assert not {
        "SSH_CONNECTION",
        "BROWSER",
        "GEMINI_HOME",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE",
    } & set(env)
    # The service itself still reads the boss's GEMINI_HOME.
    assert os.environ["GEMINI_HOME"].endswith("p1")

    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 50000 10.0.0.1 22")
    monkeypatch.setenv("BROWSER", "firefox")
    monkeypatch.setenv("GEMINI_HOME", str(tmp_path / "my-gemini"))
    monkeypatch.setenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "1")
    env = provider_environment(("agy",))
    assert env["SSH_CONNECTION"] == "10.0.0.2 50000 10.0.0.1 22"
    assert env["BROWSER"] == "firefox"
    assert env["GEMINI_HOME"] == str(tmp_path / "my-gemini")
    assert env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"

    # File-backed ACP storage marks T3's profile, stripping both GEMINI_HOME and CLI token storage.
    monkeypatch.setenv("AGY_ACP_FORCE_FILE_STORAGE", "1")
    assert not {
        "AGY_ACP_FORCE_FILE_STORAGE",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE",
        "GEMINI_HOME",
    } & set(provider_environment(("agy",)))


@pytest.mark.parametrize("value", [None, False, True])
def test_codex_yolo_requires_explicit_option(tmp_path: Path, value: bool | None) -> None:
    options: dict[str, str | int | float | bool] = (
        {} if value is None else {"dangerously_bypass_approvals_and_sandbox": value}
    )
    prepared = CodexAdapter().prepare(request(tmp_path, "codex", provider_options=options))
    # Without it the permissions are the config's to resolve: a one-off app-server.
    assert prepared.keep_alive is (value is True)
    assert _bridged(prepared) == ("bypass" if value is True else "config")
    assert _app_server(prepared)[1:] == ("app-server",)


def test_codex_fixed_permissions_keep_an_app_server_on_every_turn(tmp_path: Path) -> None:
    """Only options that fix every permission keep an app-server (ADR-0120)."""
    fixed: tuple[tuple[dict[str, str | int | float | bool], str], ...] = (
        ({"approve_for_me": True}, "approve-for-me"),
        ({"dangerously_bypass_approvals_and_sandbox": True, "sandbox": "read-only"}, "bypass"),
    )
    for options, mode in fixed:
        for session_id in (None, "thread-1"):
            prepared = CodexAdapter().prepare(
                request(tmp_path, "codex", session_id=session_id, provider_options=options)
            )
            assert prepared.keep_alive and _bridged(prepared) == mode
            assert prepared.stdin is not None
            assert json.loads(prepared.stdin)["session_id"] == session_id
            # A run that is not kept, or a resume no kept process serves, runs the same
            # app-server bridge, ended with its turn.
            unkept = prepared.unkept
            assert unkept is not None and not unkept.keep_alive and unkept.unkept is None
            assert _bridge_flags(unkept) == _bridge_flags(prepared)
            assert _app_server(unkept) == _app_server(prepared)
            assert unkept.stdin == prepared.stdin
            if mode == "approve-for-me":
                assert _app_server(prepared)[2:] == (
                    "--config",
                    'approvals_reviewer="auto_review"',
                    "--config",
                    'approval_policy="on-request"',
                    "--config",
                    'sandbox_mode="workspace-write"',
                )
    resolved: tuple[dict[str, str | int | float | bool], ...] = (
        {"sandbox": "workspace-write"},
        {"approve_for_me": False},
    )
    for other_options in resolved:
        prepared = CodexAdapter().prepare(
            request(tmp_path, "codex", provider_options=other_options)
        )
        assert _bridged(prepared) == "config" and not prepared.keep_alive
    approve: dict[str, str | int | float | bool] = {"approve_for_me": True}
    for other in ({"sandbox": "read-only"}, {"dangerously_bypass_approvals_and_sandbox": True}):
        with pytest.raises(ValueError, match="cannot be combined"):
            CodexAdapter().prepare(
                request(tmp_path, "codex", provider_options={**approve, **other})
            )


def test_codex_config_fingerprint_covers_rules_and_a_relative_codex_home(tmp_path: Path) -> None:
    rules = tmp_path / "home" / "rules"
    rules.mkdir(parents=True)
    (rules / "a.rules").write_text("x")
    project = tmp_path / ".codex" / "rules"
    project.mkdir(parents=True)
    (project / "b.rules").write_text("y")
    env = {"CODEX_HOME": "home"}
    before = codex._launch_inputs(tmp_path, "codex", env)  # pyright: ignore[reportPrivateUsage]
    paths = {cast(tuple[object, ...], entry)[0] for entry in before}
    assert {str(rules.resolve() / "a.rules"), str(project.resolve() / "b.rules")} <= paths
    (project / "b.rules").write_text("changed")
    assert codex._launch_inputs(tmp_path, "codex", env) != before  # pyright: ignore[reportPrivateUsage]


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_codex_config_fingerprint_sees_rule_links_and_project_roots(tmp_path: Path) -> None:
    def fingerprint() -> tuple[object, ...]:
        return codex._launch_inputs(inner, "codex", {"CODEX_HOME": str(tmp_path / "home")})  # pyright: ignore[reportPrivateUsage]

    inner = tmp_path / "outer" / "inner"
    rules = inner / ".codex" / "rules"
    rules.mkdir(parents=True)
    target = tmp_path / "target.rules"
    target.write_text("x")
    (rules / "a.rules").symlink_to(target)
    (inner / ".git").mkdir()
    (inner / ".git" / "HEAD").write_text("ref")
    before = fingerprint()
    # A link replaced by a regular file with the same content is a change: Codex skips links.
    (rules / "a.rules").unlink()
    (rules / "a.rules").write_text("x")
    times = target.stat()
    os.utime(rules / "a.rules", ns=(times.st_atime_ns, times.st_mtime_ns))
    replaced = fingerprint()
    assert replaced != before
    # So is removing the inner project root, which moves the project to an outer directory ...
    (inner / ".git" / "HEAD").unlink()
    (inner / ".git").rmdir()
    removed = fingerprint()
    assert removed != replaced
    # ... and a `.git` file (a worktree's) turning into a directory without HEAD, which is none.
    (inner / ".git").write_text("gitdir: elsewhere")
    pointer = fingerprint()
    assert pointer != removed
    (inner / ".git").unlink()
    (inner / ".git").mkdir()
    assert fingerprint() != pointer


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable permissions")
def test_codex_launch_inputs_cover_every_toml_and_the_executable(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    executable = _fake_executable(tmp_path / "bin", "codex")
    env = {"CODEX_HOME": str(home), "PATH": str(executable.parent)}

    def inputs() -> tuple[object, ...]:
        return codex._launch_inputs(tmp_path, "codex", env)  # pyright: ignore[reportPrivateUsage]

    before = inputs()
    (home / "environments.toml").write_text("include_local = false")
    with_environments = inputs()
    assert with_environments != before
    replacement = _fake_executable(tmp_path / "other", "codex")
    replacement.write_text("#!/bin/sh\necho upgraded\n")
    os.replace(replacement, executable)
    assert inputs() != with_environments


def test_codex_rollout_state_follows_the_sessions_log(tmp_path: Path) -> None:
    day = tmp_path / "home" / "sessions" / "2026" / "11" / "24"
    day.mkdir(parents=True)
    rollout = day / "rollout-2026-11-24T10-00-00-thread-1.jsonl"
    rollout.write_text("one")
    env = {"CODEX_HOME": str(tmp_path / "home")}

    def state(session_id: str) -> tuple[object, ...]:
        return codex._rollout_state(tmp_path, env, session_id)  # pyright: ignore[reportPrivateUsage]

    before = state("thread-1")
    assert [cast(tuple[object, ...], entry)[0] for entry in before] == [str(rollout.resolve())]
    assert state("thread-2") == ()
    rollout.write_text("one, two")
    assert state("thread-1") != before


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_codex_launch_inputs_follow_a_linked_git_to_its_head(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    real_git = tmp_path / "real-git"
    real_git.mkdir()
    (real_git / "HEAD").write_text("ref")
    (work / ".git").symlink_to(real_git)
    env = {"CODEX_HOME": str(tmp_path / "home")}

    def inputs() -> tuple[object, ...]:
        return codex._launch_inputs(work, "codex", env)  # pyright: ignore[reportPrivateUsage]

    before = inputs()
    entries = [cast(tuple[object, ...], entry) for entry in before]
    # The lstat keeps saying it is a link, and its target is recorded as well as its HEAD.
    kinds = [entry[1] for entry in entries if entry[0] == str(work / ".git")]
    assert kinds == ["link", "directory"]
    assert any(entry[0] == str(work / ".git" / "HEAD") for entry in entries)
    (real_git / "HEAD").unlink()
    assert inputs() != before


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_codex_launch_inputs_see_config_and_rules_permissions(tmp_path: Path) -> None:
    home = tmp_path / "home"
    rules = home / "rules"
    rules.mkdir(parents=True)
    config = home / "config.toml"
    config.write_text("a")
    (rules / "a.rules").write_text("x")
    env = {"CODEX_HOME": str(home)}

    def inputs() -> tuple[object, ...]:
        return codex._launch_inputs(tmp_path, "codex", env)  # pyright: ignore[reportPrivateUsage]

    before = inputs()
    config.chmod(0)
    try:
        assert inputs() != before
    finally:
        config.chmod(0o644)
    # Restoring config.toml advances its ctime, so snapshot fresh before testing rules.
    before_rules = inputs()
    (rules / "a.rules").chmod(0)
    try:
        assert inputs() != before_rules
    finally:
        (rules / "a.rules").chmod(0o644)


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_codex_launch_inputs_track_a_linked_git_target_file(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    target = tmp_path / "gitdir-pointer"
    target.write_text("gitdir: elsewhere")
    (work / ".git").symlink_to(target)
    env = {"CODEX_HOME": str(tmp_path / "home")}

    def inputs() -> tuple[object, ...]:
        return codex._launch_inputs(work, "codex", env)  # pyright: ignore[reportPrivateUsage]

    before = inputs()
    entries = [cast(tuple[object, ...], entry) for entry in before]
    # The link is recorded as one, and its target file's own state is recorded too.
    kinds = [entry[1] for entry in entries if entry[0] == str(work / ".git")]
    assert kinds == ["link", "file"]
    target.chmod(0)
    try:
        assert inputs() != before
    finally:
        target.chmod(0o644)


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_codex_directory_handles_a_symlink_loop(tmp_path: Path) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    assert codex._directory(loop).is_absolute()  # pyright: ignore[reportPrivateUsage]
    assert isinstance(
        codex._launch_inputs(loop, "codex", {"CODEX_HOME": str(tmp_path / "home")}),  # pyright: ignore[reportPrivateUsage]
        tuple,
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory permissions")
def test_codex_launch_inputs_see_an_unlistable_config_folder(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    config = home / "config.toml"
    config.write_text("a")
    env = {"CODEX_HOME": str(home)}

    def inputs() -> tuple[object, ...]:
        return codex._launch_inputs(tmp_path, "codex", env)  # pyright: ignore[reportPrivateUsage]

    before = inputs()
    home.chmod(0o111)
    try:
        # Codex still opens config.toml by name, so its state stays in the signature even
        # though the folder itself cannot be listed.
        unlisted = inputs()
        assert unlisted != before
        config.write_text("a much longer value")
        changed = inputs()
        assert changed != unlisted
        config.chmod(0)
        assert inputs() != changed
    finally:
        home.chmod(0o755)
        config.chmod(0o644)


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory permissions")
def test_codex_launch_inputs_see_an_unreadable_rules_folder(tmp_path: Path) -> None:
    rules = tmp_path / "home" / "rules"
    rules.mkdir(parents=True)
    env = {"CODEX_HOME": str(tmp_path / "home")}

    def inputs() -> tuple[object, ...]:
        return codex._launch_inputs(tmp_path, "codex", env)  # pyright: ignore[reportPrivateUsage]

    before = inputs()
    rules.chmod(0)
    try:
        assert inputs() != before
    finally:
        rules.chmod(0o755)


def _bridge_flags(prepared: base.PreparedCommand) -> list[tuple[str, str]]:
    """The flags an app-server bridge command gives the bridge itself."""
    argv = prepared.argv
    assert argv[:3] == (
        sys.executable,
        "-I",
        str(Path(codex.__file__).with_name("codex_app_server.py")),
    )
    separator = argv.index("--")
    assert argv[separator - 1] == ("--keep-alive" if prepared.keep_alive else "--one-shot")
    assert prepared.keep_stdin_open
    flags = argv[3 : separator - 1]
    return list(zip(flags[::2], flags[1::2], strict=True))


def _app_server(prepared: base.PreparedCommand) -> tuple[str, ...]:
    """The app-server command line a bridge command starts."""
    command = prepared.argv[prepared.argv.index("--") + 1 :]
    assert command[1] == "app-server"
    return command


def _bridged(prepared: base.PreparedCommand) -> str:
    """The permission mode of an app-server bridge command."""
    return dict(_bridge_flags(prepared))["--permissions"]


def test_codex_yolo_requires_boolean(tmp_path: Path) -> None:
    with pytest.raises(
        ValueError, match="dangerously_bypass_approvals_and_sandbox must be a boolean"
    ):
        CodexAdapter().prepare(
            request(
                tmp_path,
                "codex",
                provider_options={"dangerously_bypass_approvals_and_sandbox": "true"},
            )
        )


def test_codex_adapter_preserves_final_message_and_session() -> None:
    payload = b"\n".join(
        (
            json.dumps(
                {
                    "type": "thread.started",
                    "thread_id": "0199a213-81c0-7800-8aa1-bbab2a035a53",
                }
            ).encode(),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"id": "item_1", "type": "agent_message", "text": "finished"},
                }
            ).encode(),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 12, "output_tokens": 3},
                }
            ).encode(),
        )
    )

    result = CodexAdapter().parse(0, payload, b"")

    assert result.status is InvocationStatus.SUCCEEDED
    assert result.output == "finished"
    assert result.session_id == "0199a213-81c0-7800-8aa1-bbab2a035a53"


@pytest.mark.parametrize("output_tokens", [0, 3])
def test_codex_adapter_fails_turn_without_reply(output_tokens: int) -> None:
    # The model can close a turn with no reply whether or not it spent tokens.
    usage = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": output_tokens}
    payload = b"\n".join(
        (
            json.dumps({"type": "thread.started", "thread_id": "session-1"}).encode(),
            json.dumps({"type": "turn.started"}).encode(),
            json.dumps({"type": "turn.completed", "usage": usage}).encode(),
        )
    )

    result = CodexAdapter().parse(0, payload, b"")

    assert result.status is InvocationStatus.FAILED
    assert result.session_id == "session-1"
    assert result.error_message == "codex turn completed without a reply"


def test_codex_adapter_preserves_blocked_failure() -> None:
    payload = b"\n".join(
        (
            json.dumps({"type": "thread.started", "thread_id": "session-1"}).encode(),
            json.dumps(
                {
                    "type": "turn.failed",
                    "error": {"message": "Approval required for command execution"},
                }
            ).encode(),
        )
    )

    result = CodexAdapter().parse(1, payload, b"")

    assert result.status is InvocationStatus.BLOCKED
    assert result.session_id == "session-1"
    assert result.error_message == "Approval required for command execution"


def test_codex_adapter_marks_rejected_credentials_blocked() -> None:
    payload = json.dumps(
        {
            "type": "turn.failed",
            "error": {
                "message": "unexpected status 401 Unauthorized: Missing bearer authentication"
            },
        }
    ).encode()

    assert CodexAdapter().parse(1, payload, b"").status is InvocationStatus.BLOCKED


def test_claude_logged_out_result_is_blocked() -> None:
    payload = {
        "type": "result",
        "subtype": "success",
        "is_error": True,
        "result": "Not logged in · Please run /login",
    }

    result = ClaudeAdapter().parse(1, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.BLOCKED


def test_codex_adapter_preserves_standalone_error() -> None:
    payload = json.dumps({"type": "error", "message": "Authentication required"}).encode()

    result = CodexAdapter().parse(1, payload, b"")

    assert result.status is InvocationStatus.BLOCKED
    assert result.error_message == "Authentication required"


@pytest.mark.parametrize(
    ("phase", "expected"),
    [("final_answer", "delivery"), ("commentary", "latest"), (None, "latest")],
)
def test_codex_captured_phase_precedence(phase: str | None, expected: str) -> None:
    events = [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "phase": phase, "text": "delivery"},
        },
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "phase": "commentary", "text": "latest"},
        },
        {"type": "turn.completed"},
    ]
    payload = b"".join(codex._capture_line(json.dumps(event).encode()) for event in events)  # pyright: ignore[reportPrivateUsage]
    result = CodexAdapter().parse(0, payload, b"")
    assert result.status is InvocationStatus.SUCCEEDED
    assert result.output == expected


def test_codex_adapter_requires_a_terminal_turn_event() -> None:
    payload = json.dumps(
        {"type": "item.completed", "item": {"type": "agent_message", "text": "partial"}}
    ).encode()

    result = CodexAdapter().parse(0, payload, b"")

    assert result.status is InvocationStatus.FAILED
    assert result.output == "partial"
    assert result.error_message == "codex stream ended without a completion event"


def test_claude_permission_denials_block_only_a_failed_run(tmp_path: Path) -> None:
    # Claude 2.1.308 reports subtype=success when the model finishes after a denied tool call.
    payload = {
        "type": "result",
        "subtype": "success",
        "result": "FINISHED",
        "session_id": "session-2",
        "is_error": False,
        "permission_denials": [{"tool": "Bash"}],
    }

    succeeded = ClaudeAdapter().parse(0, json.dumps(payload).encode(), b"")
    failed = ClaudeAdapter().parse(1, json.dumps({**payload, "is_error": True}).encode(), b"")

    assert succeeded.status is InvocationStatus.SUCCEEDED
    assert succeeded.output == "FINISHED"
    assert failed.status is InvocationStatus.BLOCKED
    assert failed.output == "FINISHED"
    # Success stays success, with a warning that names the denied tools.
    assert len(succeeded.warnings) == 1
    assert "denied 1 tool call(s)" in succeeded.warnings[0]
    clean = ClaudeAdapter().parse(
        0, json.dumps({**payload, "permission_denials": []}).encode(), b""
    )
    assert clean.warnings == ()
    # CodeBuddy only reports the denial in the tool result; the capture keeps a marker of it.
    capture = CodeBuddyAdapter().prepare(request(tmp_path, "codebuddy")).capture_line
    assert capture is not None
    text = "Error: Permission to use Bash has been denied because this tool requires approval"
    denial = {
        "type": "user",
        "parent_tool_use_id": None,
        "message": {
            "content": [{"type": "tool_result", "content": [{"type": "text", "text": text}]}]
        },
    }
    captured = capture(json.dumps(denial).encode()) + capture(
        json.dumps({**payload, "permission_denials": []}).encode()
    )
    warned = CodeBuddyAdapter().parse(0, captured, b"")
    assert warned.status is InvocationStatus.SUCCEEDED
    assert "codebuddy denied 1 tool call(s) (Bash)" in warned.warnings[0]


def test_claude_structured_error_preserves_message() -> None:
    payload = {
        "type": "result",
        "subtype": "error_max_turns",
        "errors": ["maximum turns reached " + "x" * 10_000],
        "usage": {"output_tokens": 10},
        "num_turns": 4,
    }

    result = ClaudeAdapter().parse(0, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.FAILED
    assert result.error_message is not None
    assert "maximum turns reached" in result.error_message
    assert len(result.error_message) == 512  # a long provider error is summarized, bounded


def test_claude_api_error_uses_output_instead_of_success_subtype() -> None:
    payload = {
        "type": "result",
        "subtype": "success",
        "is_error": True,
        "result": "API Error: 500 Internal server error",
        "session_id": "session-error",
    }

    result = ClaudeAdapter().parse(1, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.FAILED
    assert result.output == "API Error: 500 Internal server error"
    assert result.error_message == "API Error: 500 Internal server error"
    assert result.session_id == "session-error"


def test_claude_non_success_subtype_still_describes_partial_output() -> None:
    payload = {
        "type": "result",
        "subtype": "error_max_turns",
        "is_error": True,
        "result": "partial",
    }

    result = ClaudeAdapter().parse(0, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.FAILED
    assert result.error_message == "error_max_turns"


@pytest.mark.parametrize("filtered", [False, True])
def test_claude_incomplete_stream_preserves_session_without_partial_output(
    tmp_path: Path, filtered: bool
) -> None:
    lines = (
        json.dumps({"type": "system", "subtype": "init", "session_id": "session-partial"}).encode(),
        json.dumps({"type": "stream_event", "event": {"type": "content_block_delta"}}).encode(),
    )
    capture = ClaudeAdapter().prepare(InvocationRequest("claude", "work", tmp_path)).capture_line
    assert capture is not None
    payload = b"".join(map(capture, lines)) if filtered else b"\n".join(lines)

    result = ClaudeAdapter().parse(1, payload, b"")

    assert result.status is InvocationStatus.FAILED
    assert result.output == ""
    assert result.session_id == "session-partial"


def test_claude_refusal_is_blocked() -> None:
    payload = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "stop_reason": "refusal",
        "result": "I cannot help with credit card fraud.",
    }

    result = ClaudeAdapter().parse(0, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.BLOCKED
    assert result.output == "I cannot help with credit card fraud."
    assert result.error_message == "claude refused the request"


def test_antigravity_adapter_passes_prompt_session_and_explicit_options(tmp_path: Path) -> None:
    options: dict[str, str | int | float | bool] = {
        "model": "gemini-3.7-flash-high",
        "sandbox": True,
        **AGY_YOLO,
    }
    prepared = AntigravityAdapter().prepare(
        request(tmp_path, "antigravity", session_id="conversation-1", provider_options=options)
    )

    assert prepared.argv == (
        sys.executable,
        "-I",
        "-m",
        "agentnave.agy_acp",
        "--keep-alive",
        "--turn-option",
        "model",
        "--",
        "agy",
        "acp",
        "--dangerously-skip-permissions",
        "--sandbox=true",
    )
    assert prepared.stdin is not None
    assert json.loads(prepared.stdin) == {
        "prompt": "do the task",
        "cwd": str(tmp_path),
        "session_id": "conversation-1",
        "model": "gemini-3.7-flash-high",
    }
    assert prepared.keep_stdin_open and prepared.keep_alive and prepared.model_from_result_only
    assert prepared.unkept is not None and "--one-shot" in prepared.unkept.argv


def test_antigravity_auto_and_explicit_false_use_one_shot(tmp_path: Path) -> None:
    native: list[dict[str, str | int | float | bool]] = [
        {},
        {"dangerously_skip_permissions": False},
        {"mode": "auto"},
    ]
    adapter = AntigravityAdapter()
    for options in native:
        invocation = request(tmp_path, "antigravity", provider_options=options)
        prepared = adapter.prepare(invocation)
        assert prepared.keep_stdin_open and not prepared.keep_alive
        assert (
            "--one-shot" in prepared.argv and "--dangerously-skip-permissions" not in prepared.argv
        )
        assert adapter.can_answer_questions(invocation)
    for option, value in (
        ("interactive", True),
        ("print_timeout", True),
        ("disable_slash_commands", True),
        ("project", True),
        ("agent", "custom"),
    ):
        with pytest.raises(ValueError, match="unsupported antigravity options"):
            adapter.prepare(
                request(tmp_path, "antigravity", provider_options={option: value, **AGY_YOLO})
            )
    assert "agent" not in adapter.options_description


def test_antigravity_adapter_parses_documented_json_contract() -> None:
    payload = {
        "conversation_id": "conversation-2",
        "status": "SUCCESS",
        "response": "finished\n",
        "duration_seconds": 3.5,
        "num_turns": 2,
        "usage": {"total_tokens": 42},
    }

    event = {"event": "result", "result": payload}
    result = AntigravityAdapter().parse(0, json.dumps(event).encode(), b"")

    assert result.status is InvocationStatus.SUCCEEDED
    assert result.output == "finished\n"
    assert result.session_id == "conversation-2"


def test_antigravity_waiting_status_is_blocked() -> None:
    payload = {
        "conversation_id": "conversation-3",
        "status": "WAITING",
        "response": "",
    }

    event = {"event": "result", "result": payload}
    result = AntigravityAdapter().parse(0, json.dumps(event).encode(), b"")

    assert result.status is InvocationStatus.BLOCKED
    assert result.error_message == "antigravity stopped with status WAITING"


def test_antigravity_authentication_error_is_blocked() -> None:
    payload = {
        "conversation_id": "",
        "status": "ERROR",
        "response": "",
        "error": "authentication required",
    }

    event = {"event": "result", "result": payload}
    result = AntigravityAdapter().parse(1, json.dumps(event).encode(), b"")

    assert result.status is InvocationStatus.BLOCKED
    assert result.session_id is None
    assert result.error_message == "authentication required"


def test_antigravity_adapter_strips_host_and_t3_acp_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTIGRAVITY_APP_DATA_DIR", raising=False)
    monkeypatch.delenv("AGY_ACP_FORCE_FILE_STORAGE", raising=False)
    monkeypatch.delenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", raising=False)
    monkeypatch.delenv("GEMINI_HOME", raising=False)
    adapter = AntigravityAdapter()
    plain = adapter.prepare(request(tmp_path, "antigravity", provider_options=AGY_YOLO))
    assert "ANTIGRAVITY_CONVERSATION_ID" in plain.unset_env
    assert "ANTIGRAVITY_LS_ADDRESS" in plain.unset_env
    assert "ANTIGRAVITY_APP_DATA_DIR" in plain.unset_env
    assert "AGY_ACP_FORCE_FILE_STORAGE" in plain.unset_env
    assert "AGY_CLI_FORCE_FILE_TOKEN_STORAGE" not in plain.unset_env
    assert "GEMINI_HOME" not in plain.unset_env

    monkeypatch.setenv("ANTIGRAVITY_APP_DATA_DIR", str(tmp_path / "profile/antigravity-acp"))
    from_t3 = adapter.prepare(request(tmp_path, "antigravity", provider_options=AGY_YOLO))
    usage = adapter.usage_query(None)
    assert "GEMINI_HOME" in from_t3.unset_env
    assert "AGY_CLI_FORCE_FILE_TOKEN_STORAGE" in from_t3.unset_env
    assert usage is not None and "GEMINI_HOME" in usage.unset_env
    assert "AGY_CLI_FORCE_FILE_TOKEN_STORAGE" in usage.unset_env


def test_a_clean_antigravity_account_runs_in_its_home_with_file_token_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.core import InvocationManager
    from agentnave.processes import provider_environment

    home = tmp_path / "clean-agy"
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "clean-agy",
                        "provider": "antigravity",
                        "label": "干净",
                        "dir": str(home),
                        "managed": True,
                        "kind": "clean",
                    }
                ],
            }
        )
    )
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    # A T3 profile (or a user) already sets the storage variable, and a legacy profile home.
    monkeypatch.setenv("ANTIGRAVITY_APP_DATA_DIR", str(tmp_path / "profile/antigravity-acp"))
    monkeypatch.setenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "0")
    monkeypatch.setenv("GEMINI_HOME", str(tmp_path / "gemini"))
    monkeypatch.setattr(sys, "platform", "linux")
    prepared = InvocationManager().prepare(
        replace(request(tmp_path, "antigravity", provider_options=AGY_YOLO), account="clean-agy")
    )
    child = {
        **provider_environment(prepared.argv, unset_env=prepared.unset_env),
        **prepared.extra_env,
    }
    assert child["HOME"] == str(home)
    assert child["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert "GEMINI_HOME" not in child


def test_antigravity_result_falls_back_to_stream_session_id() -> None:
    stdout = b"\n".join(
        (
            json.dumps({"event": "init", "conversation_id": "conversation-partial"}).encode(),
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "conversation_id": "",
                        "status": "ERROR",
                        "response": "",
                        "error": "provider failed",
                    },
                }
            ).encode(),
        )
    )

    result = AntigravityAdapter().parse(1, stdout, b"")

    assert result.session_id == "conversation-partial"


def test_antigravity_result_uses_stderr_before_generic_status_message() -> None:
    stdout = json.dumps(
        {
            "event": "result",
            "result": {
                "conversation_id": "conversation-4",
                "status": "ERROR",
                "response": "",
            },
        }
    ).encode()

    result = AntigravityAdapter().parse(1, stdout, b"authentication required")

    assert result.status is InvocationStatus.BLOCKED
    assert result.error_message == "authentication required"


def test_antigravity_soft_permission_denial_is_blocked() -> None:
    stdout = json.dumps(
        {
            "event": "result",
            "result": {
                "conversation_id": "conversation-5",
                "status": "SUCCESS",
                "response": "",
            },
        }
    ).encode()

    notice = (
        b"a tool required the write_file permission that headless mode cannot prompt for, "
        b"so it was auto-denied"
    )
    result = AntigravityAdapter().parse(0, stdout, notice)

    assert result.status is InvocationStatus.BLOCKED
    assert result.error_message == notice.decode()


@pytest.mark.parametrize(
    ("last_step", "status"),
    [
        ({"step_type": "agent_response", "state": "DONE"}, InvocationStatus.SUCCEEDED),
        ({"step_type": "unknown", "state": "DONE"}, InvocationStatus.FAILED),
    ],
)
def test_antigravity_recovered_error_succeeds_only_after_final_reply(
    tmp_path: Path, last_step: dict[str, object], status: InvocationStatus
) -> None:
    stale_error = "API error (attempt 1): request failed: EOF"
    tool_step = {"step_type": "tool", "state": "DONE", "tool_info": {"output": "hidden" * 9}}
    lines = (
        json.dumps({"event": "step_update", "step_update": tool_step}).encode(),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "agent_response",
                    "state": "DONE",
                    "text_delta": "OK",
                },
            }
        ).encode(),
        json.dumps({"event": "step_update", "step_update": last_step}).encode(),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conversation-6",
                    "status": "ERROR",
                    "response": "OK\n",
                    "error": stale_error,
                },
            }
        ).encode(),
    )
    capture = (
        AntigravityAdapter()
        .prepare(request(tmp_path, "antigravity", provider_options=AGY_YOLO))
        .capture_line
    )
    assert capture is not None
    stdout = b"".join(capture(line) for line in lines)
    assert b"hidden" not in stdout

    result = AntigravityAdapter().parse(0, stdout, b"")

    assert result.status is status
    assert result.output == "OK\n"
    assert result.session_id == "conversation-6"
    assert result.error_message == (None if status is InvocationStatus.SUCCEEDED else stale_error)


def test_antigravity_capture_keeps_session_after_result(tmp_path: Path) -> None:
    events: list[dict[str, object]] = [
        {"event": "init", "conversation_id": "conversation-b"},
        {
            "event": "result",
            "conversation_id": "conversation-a",
            "result": {"status": "SUCCESS", "response": "OK"},
        },
        {"event": "step_update", "conversation_id": "conversation-b", "step_update": {}},
    ]
    lines = [json.dumps(event).encode() for event in events]
    capture = (
        AntigravityAdapter()
        .prepare(request(tmp_path, "antigravity", provider_options=AGY_YOLO))
        .capture_line
    )
    assert capture is not None

    raw = AntigravityAdapter().parse(0, b"\n".join(lines), b"")
    captured = AntigravityAdapter().parse(0, b"".join(capture(line) for line in lines), b"")

    assert captured.session_id == raw.session_id == "conversation-b"


def test_antigravity_stream_without_result_is_failed() -> None:
    payload = b"\n".join(
        (
            json.dumps({"event": "init", "conversation_id": "conversation-partial"}).encode(),
            json.dumps({"event": "step_update", "step_update": {"text_delta": "partial"}}).encode(),
        )
    )

    result = AntigravityAdapter().parse(0, payload, b"")

    assert result.status is InvocationStatus.FAILED
    assert result.output == ""
    assert result.session_id == "conversation-partial"
    assert result.error_message == "antigravity stream ended without a valid result event"


@pytest.mark.parametrize("option", ["sandbox", "dangerously_skip_permissions"])
def test_antigravity_permission_option_requires_boolean(tmp_path: Path, option: str) -> None:
    with pytest.raises(ValueError, match=f"{option} must be boolean"):
        AntigravityAdapter().prepare(
            request(tmp_path, "antigravity", provider_options={**AGY_YOLO, option: "true"})
        )


def test_grok_adapter_uses_private_prompt_file_and_explicit_options(tmp_path: Path) -> None:
    prepared = GrokAdapter().prepare(
        request(tmp_path, "grok", provider_options={"effort": "high", "max_turns": 8})
    )
    prompt_path = prepared.cleanup_paths[0]
    try:
        assert prompt_path.read_text() == "do the task"
        if os.name == "posix":
            assert stat.S_IMODE(prompt_path.stat().st_mode) == 0o600
        assert prepared.argv[:7] == (
            "grok",
            "--prompt-file",
            str(prompt_path),
            "--output-format",
            "streaming-json",
            "--verbatim",
            "--cwd",
        )
        assert prepared.argv[-4:] == ("--reasoning-effort", "high", "--max-turns", "8")
        # A new conversation is named up front, so a cancelled run can still be continued.
        assert prepared.session_id is not None
        assert str(uuid.UUID(prepared.session_id)) == prepared.session_id
        assert f"--session-id={prepared.session_id}" in prepared.argv
        resumed = GrokAdapter().prepare(request(tmp_path, "grok", session_id="s-old"))
        resumed.cleanup_paths[0].unlink()
        assert "--resume=s-old" in resumed.argv and resumed.session_id == "s-old"
        assert not any(item.startswith("--session-id") for item in resumed.argv)
    finally:
        prompt_path.unlink()


def test_grok_adapter_returns_only_final_text_block() -> None:
    payload = b"\n".join(
        (
            json.dumps({"type": "thought", "data": "working"}).encode(),
            json.dumps({"type": "text", "data": "intermediate narration"}).encode(),
            json.dumps({"type": "usage", "usage": {"total_tokens": 10}}).encode(),
            json.dumps({"type": "text", "data": "fin"}).encode(),
            json.dumps({"type": "text", "data": "ished"}).encode(),
            json.dumps(
                {
                    "type": "end",
                    "stopReason": "end_turn",
                    "sessionId": "session-3",
                    "usage": {"total_tokens": 42},
                    "num_turns": 2,
                    "total_cost_usd": 0.01,
                }
            ).encode(),
        )
    )

    result = GrokAdapter().parse(0, payload, b"")

    assert result.status is InvocationStatus.SUCCEEDED
    assert result.output == "finished"
    assert result.session_id == "session-3"


def test_grok_adapter_does_not_report_max_turns_as_success() -> None:
    payload = b"\n".join(
        (
            json.dumps({"type": "text", "data": "partial"}).encode(),
            json.dumps(
                {"type": "end", "stopReason": "MaxTurns", "sessionId": "session-4"}
            ).encode(),
        )
    )

    result = GrokAdapter().parse(0, payload, b"")

    assert result.status is InvocationStatus.FAILED
    assert result.output == "partial"
    assert result.error_message == "grok stopped with reason MaxTurns"


def test_grok_incomplete_stream_does_not_return_intermediate_text() -> None:
    payload = b"\n".join(
        (
            json.dumps({"type": "thought", "data": "working"}).encode(),
            json.dumps({"type": "text", "data": "intermediate narration"}).encode(),
        )
    )

    result = GrokAdapter().parse(1, payload, b"")

    assert result.status is InvocationStatus.FAILED
    assert result.output == ""


def test_grok_documented_error_object_preserves_blocked_reason() -> None:
    payload = {"type": "error", "message": "Authentication required"}

    result = GrokAdapter().parse(1, json.dumps(payload).encode(), b"")

    assert result.status is InvocationStatus.BLOCKED
    assert result.error_message == "Authentication required"


def test_grok_refusal_is_blocked() -> None:
    payload = b"\n".join(
        (
            json.dumps({"type": "text", "data": "cannot comply"}).encode(),
            json.dumps({"type": "end", "stopReason": "refusal"}).encode(),
        )
    )

    result = GrokAdapter().parse(0, payload, b"")

    assert result.status is InvocationStatus.BLOCKED


def test_grok_invalid_prompt_encoding_does_not_create_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_temp_file(*_args: object, **_kwargs: object) -> tuple[int, str]:
        pytest.fail("temp file created before prompt encoding")

    monkeypatch.setattr("agentnave.adapters.grok.tempfile.mkstemp", unexpected_temp_file)
    invalid = InvocationRequest("grok", "\ud800", tmp_path)

    with pytest.raises(UnicodeEncodeError):
        GrokAdapter().prepare(invalid)


@pytest.mark.claude_tui
def test_adapter_rejects_implicit_or_unknown_provider_overrides(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unsupported claude options"):
        ClaudeAdapter().prepare(
            request(tmp_path, "claude", provider_options={"dangerously_skip_permissions": True})
        )

    with pytest.raises(ValueError, match="unsupported antigravity options"):
        AntigravityAdapter().prepare(
            request(
                tmp_path,
                "antigravity",
                provider_options={"unsupported_permission_option": True, **AGY_YOLO},
            )
        )

    with pytest.raises(ValueError, match="unsupported codebuddy options"):
        CodeBuddyAdapter().prepare(
            request(
                tmp_path,
                "codebuddy",
                provider_options={"max_turns": 8},
            )
        )

    with pytest.raises(ValueError, match="unsupported codex options"):
        CodexAdapter().prepare(
            request(tmp_path, "codex", provider_options={"approval_policy": "never"})
        )

    with pytest.raises(ValueError, match="codex sandbox must be one of"):
        CodexAdapter().prepare(request(tmp_path, "codex", provider_options={"sandbox": "full"}))


@pytest.mark.parametrize(
    ("provider", "event", "state", "tool"),
    [
        (
            "claude",
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_start",
                    "content_block": {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Bash",
                        "input": {"secret": "hidden"},
                    },
                },
            },
            "started",
            "Bash",
        ),
        (
            "codebuddy",
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "t1",
                            "content": "hidden",
                            "is_error": True,
                        }
                    ]
                },
            },
            "failed",
            None,
        ),
        (
            "codex",
            {
                "type": "item.started",
                "item": {
                    "id": "t1",
                    "type": "command_execution",
                    "status": "in_progress",
                    "command": "hidden",
                },
            },
            "in_progress",
            "command_execution",
        ),
        (
            "grok",
            {
                "type": "tool_call",
                "toolCallId": "t1",
                "toolName": "run_terminal_command",
                "status": "pending",
                "rawInput": "hidden",
            },
            "pending",
            "run_terminal_command",
        ),
        (
            "antigravity",
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "step_type": "tool",
                    "state": "ACTIVE",
                    "tool_name": "run_command",
                    "tool_info": {"parameters": "hidden"},
                },
            },
            "ACTIVE",
            "run_command",
        ),
        (
            "deepseek",
            {"type": "tool_call", "callId": "c1", "tool": "bash", "input": {"command": "hidden"}},
            "running",
            "bash",
        ),
    ],
)
def test_activity_projects_native_tool_metadata_without_inputs(
    provider: str, event: dict[str, object], state: str, tool: str | None
) -> None:
    activity = get_adapter(provider).activity(event)
    assert activity is not None
    assert activity.kind == "tool"
    assert activity.state == state
    assert activity.tool_name == tool
    assert activity.tool_call_id is not None
    assert "hidden" not in str(activity)


def test_activity_omits_thinking_and_unknown_payloads_and_bounds_public_text() -> None:
    claude = ClaudeAdapter()
    assert (
        claude.activity(
            {
                "type": "stream_event",
                "event": {"delta": {"type": "thinking_delta", "thinking": "hidden"}},
            }
        )
        is None
    )
    thought = GrokAdapter().activity({"type": "thought", "data": "hidden"})
    assert thought is not None and thought.message is None
    reasoning_events: tuple[tuple[str, dict[str, object]], ...] = (
        ("claude", {"type": "stream_event", "event": {"type": "message_start"}}),
        ("claude", {"type": "system", "subtype": "init"}),
        ("claude", {"type": "system", "subtype": "status", "status": "requesting"}),
        ("antigravity", {"event": "init"}),
        (
            "antigravity",
            {"event": "step_update", "step_update": {"step_type": "unknown", "state": "DONE"}},
        ),
        ("codebuddy", {"type": "assistant", "message": {"content": [{"type": "thinking"}]}}),
        ("codex", {"type": "turn.started"}),
        ("deepseek", {"type": "status", "phase": "step_start"}),
        ("pi", {"type": "message_update", "assistantMessageEvent": {"type": "thinking_start"}}),
        ("zcode", {"type": "turn.started"}),
    )
    for provider, event in reasoning_events:
        reasoning = get_adapter(provider).activity(event)
        assert reasoning is not None and reasoning.state == "reasoning"
    ended = get_adapter("zcode").activity({"type": "tool", "name": None, "status": "result"})
    assert ended is not None and ended.state == "completed"
    for provider in ("claude", "codebuddy", "codex", "grok", "antigravity"):
        adapter = get_adapter(provider)
        assert adapter.activity({"type": ["unknown"], "event": ["unknown"]}) is None
        assert adapter.activity({"type": "future_event", "data": "hidden"}) is None
    text = GrokAdapter().activity({"type": "text", "data": "x" * 1000})
    assert text is not None and text.message == "x" * 512


@pytest.mark.parametrize("provider", ["codex", "grok"])
def test_terminal_result_survives_invalid_event_discriminators(provider: str) -> None:
    events: list[dict[str, object]]
    if provider == "codex":
        events = [
            {"type": "thread.started", "thread_id": "session-1"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
            {"type": "turn.completed"},
        ]
    else:
        events = [
            {"type": "text", "data": "done"},
            {"type": "end", "sessionId": "session-1"},
        ]
    events.append({"type": []})
    events.append({"type": {}})
    result = get_adapter(provider).parse(
        0, "\n".join(json.dumps(event) for event in events).encode(), b""
    )
    assert result.status is InvocationStatus.SUCCEEDED
    assert result.output == "done"
    assert result.session_id == "session-1"
    failed = get_adapter(provider).parse(1, b'{"type": []}\n{"type": {}}', b"")
    assert failed.status is InvocationStatus.FAILED


def test_pi_transport_and_explicit_options(tmp_path: Path) -> None:
    adapter = get_adapter("pi")
    helper = (sys.executable, "-I", "-m", "agentnave.pi_rpc", "--")
    command = adapter.prepare(request(tmp_path, "pi"))
    assert command.argv == (*helper, "pi", "--mode", "rpc")
    assert command.stdin == b'{"prompt": "do the task"}\n' and command.keep_stdin_open
    resumed = adapter.prepare(
        request(
            tmp_path,
            "pi",
            session_id="native-session",
            provider_options={"model": "openai/example", "effort": "high"},
        )
    )
    assert resumed.argv == (
        *helper,
        "pi",
        "--mode",
        "rpc",
        "--session",
        "native-session",
        "--model",
        "openai/example",
        "--thinking",
        "high",
    )
    assert resumed.stdin == command.stdin
    with pytest.raises(ValueError, match="unsupported pi options"):
        adapter.prepare(request(tmp_path, "pi", provider_options={"api_key": "secret"}))


def test_pi_filtered_capture_preserves_only_final_reply_and_session(tmp_path: Path) -> None:
    adapter = get_adapter("pi")
    command = adapter.prepare(request(tmp_path, "pi"))
    assert command.capture_line is not None
    events = [
        {"type": "session", "id": "native-session"},
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "working"},
                    {"type": "toolCall", "arguments": {"secret": "hidden"}},
                ],
                "stopReason": "toolUse",
            },
        },
        {
            "type": "tool_execution_end",
            "result": {"content": [{"type": "image", "data": "x" * 10000}]},
        },
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "hidden"},
                    {"type": "text", "text": "final answer\u2028next\u2029line\u0085end"},
                ],
                "stopReason": "stop",
                "usage": {"cost": {"total": 0.25}},
            },
        },
        {"type": "agent_end", "messages": [{"secret": "hidden"}]},
        {"type": "agent_settled", "aborted": False},
    ]
    stream = b"".join(command.capture_line(json.dumps(event).encode()) for event in events)
    assert b"hidden" not in stream and b"image" not in stream
    result = adapter.parse(0, stream, b"")
    assert result.status is InvocationStatus.SUCCEEDED
    assert (
        result.output == "final answer\u2028next\u2029line\u0085end"
        and result.session_id == "native-session"
    )


def test_pi_foreign_session_reports_cwd_instead_of_forking() -> None:
    stderr = b"Session found in different project: /other\nFork? [y/N] Aborted.\n"
    result = get_adapter("pi").parse(0, b"", stderr)
    assert result.status is InvocationStatus.FAILED
    assert result.error_message is not None and "/other" in result.error_message


@pytest.mark.parametrize(
    ("reason", "complete"), [("stop", False), ("length", True), ("toolUse", True), ("error", True)]
)
def test_pi_does_not_treat_incomplete_or_failed_reply_as_success(
    reason: str, complete: bool
) -> None:
    events = [
        {"type": "session", "id": "native-session"},
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "partial"}],
                "stopReason": reason,
            },
        },
    ]
    if complete:
        events.append({"type": "agent_end"})
    result = get_adapter("pi").parse(
        0, "\n".join(json.dumps(event) for event in events).encode(), b""
    )
    assert result.status is InvocationStatus.FAILED
    assert result.session_id == "native-session"


@pytest.mark.parametrize(
    "error",
    [
        b"Authentication required: run /login",
        b"No API key for openai/example",
        b"No models available. Use /login to log into a provider",
    ],
)
def test_pi_authentication_failure_is_blocked(error: bytes) -> None:
    result = get_adapter("pi").parse(1, b"", error)
    assert result.status is InvocationStatus.BLOCKED
    assert result.error_message == error.decode()


def test_pi_activity_exposes_text_and_tool_names_without_private_payloads() -> None:
    adapter = get_adapter("pi")
    delta = adapter.activity(
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "text_delta", "delta": "hello"},
        }
    )
    assert delta is not None and delta.public_output == "hello" and delta.message_delta
    assert (
        adapter.activity(
            {
                "type": "message_update",
                "assistantMessageEvent": {"type": "thinking_delta", "delta": "hidden"},
            }
        )
        is None
    )
    tool = adapter.activity(
        {
            "type": "tool_execution_end",
            "toolName": "read",
            "toolCallId": "t1",
            "result": {"secret": "hidden"},
            "isError": True,
        }
    )
    assert tool is not None and tool.tool_name == "read" and tool.blocking_error is None
    assert "hidden" not in str(tool)


def test_pi_retryable_message_error_does_not_signal_execution_blocker() -> None:
    activity = get_adapter("pi").activity(
        {
            "type": "message_end",
            "message": {"role": "assistant", "stopReason": "error", "errorMessage": "overloaded"},
        }
    )
    assert activity is not None and activity.blocking_error is None


@pytest.mark.parametrize(
    "provider", ["claude", "grok", "codebuddy", "codex", "antigravity", "pi", "deepseek", "zcode"]
)
def test_restricted_tools_is_no_longer_an_option(tmp_path: Path, provider: str) -> None:
    # Seats are kept to answering by the meeting prompt (ADR-0136).
    options: dict[str, str | int | float | bool] = {"restricted_tools": True, **AGY_YOLO}
    if provider != "antigravity":
        del options["dangerously_skip_permissions"]
    with pytest.raises(ValueError, match="restricted_tools"):
        validate_provider_options(InvocationRequest(provider, "x", tmp_path, None, options))


def test_deepseek_options_become_a_temporary_patch_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = DeepSeekAdapter()

    def configured(_executable: str) -> tuple[tuple[str, str], dict[str, str]]:
        return ("gw", "gw/flash"), {"gw/flash": "gw", "gw/pro": "gw2"}

    monkeypatch.setattr(deepseek_adapter, "profile_routes", configured)
    plain = adapter.prepare(request(tmp_path, "deepseek", session_id="session-1"))
    # argv[0] may be the desktop bundle on this machine; resolution is covered elsewhere.
    assert plain.argv[1:] == (
        "--profile",
        "headless",
        "--json",
        "--session-id",
        "session-1",
    )
    assert plain.stdin == b"do the task" and plain.cleanup_paths == ()

    def patch_of(options: dict[str, ProviderOption]) -> str:
        command = adapter.prepare(request(tmp_path, "deepseek", provider_options=options))
        try:
            return Path(command.argv[command.argv.index("--patch") + 1]).read_text()
        finally:
            for path in command.cleanup_paths:
                path.unlink()

    # The default model and gateway models keep their route; the official route restores the
    # app's saved keys unless the caller says otherwise.
    assert '    provider: "gw"\n    model: "gw/flash"\n' in patch_of({"model": "gw/flash"})
    # App defaults can supply effort without pinning a model in the request. dsh's
    # patch still needs the live native identity because its config is replaced whole.
    assert (
        adapter.option_args(request(tmp_path, "deepseek", provider_options={"effort": "high"}))
        == ()
    )
    native_effort = patch_of({"effort": "high"})
    assert (
        '    provider: "gw"\n    model: "gw/flash"\n    reasoningEffort: "high"\n' in native_effort
    )
    assert "credentials" not in native_effort
    gateway = patch_of({"model": "gw/pro"})
    assert '    provider: "gw2"\n' in gateway and "credentials" not in gateway
    official = patch_of({"model": "deepseek-flash"})
    assert '    provider: "deepseek-official"\n' in official
    assert "- id: credentials\n  disabled: false\n" in official
    assert "credentials" not in patch_of({"model": "deepseek-flash", "stored_credentials": False})
    account = patch_of(
        {"model": "deepseek-flash", "provider": "deepseek-account", "stored_credentials": True}
    )
    assert '    provider: "deepseek-account"\n    model: "deepseek-flash"\n' in account
    for row in ("credentials", "authorization", "deepseek-account"):
        assert f"- id: {row}\n  disabled: false\n" in account

    def official_default(_executable: str) -> tuple[tuple[str, str], dict[str, str]]:
        return ("deepseek-official", "deepseek-flash"), {}

    monkeypatch.setattr(deepseek_adapter, "profile_routes", official_default)
    bare = adapter.prepare(request(tmp_path, "deepseek"))
    try:
        assert (
            "- id: credentials\n  disabled: false\n"
            in Path(bare.argv[bare.argv.index("--patch") + 1]).read_text()
        )
    finally:
        for path in bare.cleanup_paths:
            path.unlink()
    account_unmodeled = adapter.prepare(
        request(tmp_path, "deepseek", provider_options={"stored_credentials": False})
    )
    assert "--patch" not in account_unmodeled.argv and account_unmodeled.cleanup_paths == ()
    assert "credentials" not in patch_of({"stored_credentials": False, "effort": "high"})

    command = adapter.prepare(
        request(
            tmp_path,
            "deepseek",
            provider_options={
                "model": 'pro"\nx',
                "effort": "max",
                "permission_mode": "danger-full-access",
                "stored_credentials": True,
            },
        )
    )
    try:
        argv = command.argv
        assert argv[-1] == "--json"
        patch = Path(argv[argv.index("--patch") + 1]).read_text()
        assert (
            '    provider: "deepseek-official"\n    model: "pro\\"\\nx"\n'
            '    reasoningEffort: "max"\n'
        ) in patch
        assert "    mode: danger-full-access\n" in patch and "    policy: never\n" in patch
        assert "- id: credentials\n  disabled: false\n" in patch
        assert "tool-bash" not in patch
    finally:
        for path in command.cleanup_paths:
            path.unlink()

    invalid: list[tuple[dict[str, ProviderOption], str]] = [
        ({"provider": "gw"}, "requires model"),
        ({"permission_mode": "yolo"}, "permission_mode must be"),
        ({"stored_credentials": "yes"}, "must be a boolean"),
        ({"agent": "x"}, "unsupported deepseek options: agent"),
    ]
    for options, message in invalid:
        with pytest.raises(ValueError, match=message):
            adapter.prepare(InvocationRequest("deepseek", "x", tmp_path, None, options))

    def unavailable(_executable: str) -> tuple[None, dict[str, str]]:
        return None, {}

    monkeypatch.setattr(deepseek_adapter, "profile_routes", unavailable)
    with pytest.raises(ValueError, match="Unable to read deepseek's default model"):
        adapter.prepare(request(tmp_path, "deepseek", provider_options={"effort": "high"}))


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script")
def test_deepseek_profile_routes_withhold_the_worker_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, dump = tmp_path / "seen", tmp_path / "dsh"
    monkeypatch.setenv("AGENTNAVE_WORKER_AUTH", "sentinel-parent")
    dump.write_text(f"#!/bin/sh\n/usr/bin/env > '{seen}'\nexit 3\n")
    dump.chmod(0o755)
    assert deepseek_adapter.profile_routes(str(dump)) == (None, {})
    assert "PATH=" in seen.read_text() and "AGENTNAVE_WORKER_" not in seen.read_text()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell script")
def test_deepseek_profile_routes_run_where_a_deleted_temp_dir_cannot_break_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, dump = tmp_path / "seen", tmp_path / "dsh"
    monkeypatch.setenv("TMPDIR", str(tmp_path / "gone"))
    dump.write_text(f'#!/bin/sh\necho "$(pwd -P) ${{TMPDIR-unset}}" > {seen}\nexit 3\n')
    dump.chmod(0o755)
    assert deepseek_adapter.profile_routes(str(dump)) == (None, {})
    cwd, tmpdir = seen.read_text().split()
    assert Path(cwd).samefile(deepseek_adapter.usable_temp_dir())
    assert tmpdir == "unset"


@pytest.mark.skipif(os.name == "nt", reason="POSIX fake executable")
def test_deepseek_profile_routes_read_the_composed_entries(tmp_path: Path) -> None:
    dump = tmp_path / "dsh"
    lines = (
        "# == @deepseek-ai/dsh-base",
        "- id: agent-default-model",
        "  name: x",
        "  config:",
        "    provider: deepseek-official",
        "    model: deepseek-flash",
        "# == user",
        "- id: agent-default-model",
        "  config:",
        "    provider: 'mag''pie'",
        '    model: \\"opencode-go/v4.1\\"',
        "    reasoningEffort: high",
        "- id: jobs",
        "  config:",
        "    model: other",
        "- id: llm-pi-ai",
        "  config:",
        "    providers:",
        "      gw:",
        "        baseURL: x",
        "        models:",
        "          - id: opencode-go/v4.1",
        "            reasoningEfforts:",
        "              high: high",
        "          - id: codex/sol",
        "      gw2:",
        "        models:",
        "          - id: codex/sol",
        "          - id: grok/4",
        "    other:",
        "      skip:",
        "          - id: not-a-model",
    )
    # printf is a shell builtin; these tests run without a PATH.
    dump.write_text("#!/bin/sh\nprintf '%s\\n' " + " ".join(f'"{line}"' for line in lines) + "\n")
    dump.chmod(0o755)
    assert deepseek_adapter.profile_routes(str(dump)) == (
        ("mag'pie", "opencode-go/v4.1"),
        {"opencode-go/v4.1": "gw", "codex/sol": "gw", "grok/4": "gw2"},
    )
    assert deepseek_adapter.profile_routes(str(tmp_path / "missing")) == (None, {})
    # A failed dump must not supply defaults even if it printed a partial config.
    dump.write_text(dump.read_text() + "exit 3\n")
    assert deepseek_adapter.profile_routes(str(dump)) == (None, {})
    dump.write_text(
        "#!/bin/sh\n/bin/cat <<'CONFIG'\n- id: agent-default-model\n  config:\n"
        "    provider: !!js String('deepseek-official')\n"
        "    model: !!js String('deepseek-flash')\nCONFIG\n"
    )
    assert deepseek_adapter.profile_routes(str(dump)) == (None, {})
    adapter = DeepSeekAdapter()
    adapter.executable = lambda: str(dump)
    with pytest.raises(ValueError, match="Unable to read deepseek's default model"):
        adapter.prepare(request(tmp_path, "deepseek", provider_options={"effort": "high"}))


def test_deepseek_parse_maps_turn_end_and_keeps_only_terminal_events(tmp_path: Path) -> None:
    adapter = DeepSeekAdapter()
    capture = adapter.prepare(request(tmp_path, "deepseek")).capture_line
    assert capture is not None
    lines = [
        {"type": "session", "sessionId": "session-1", "cwd": "/w"},
        {"type": "tool_result", "callId": "c1", "status": "completed", "result": "x" * 9000},
        {
            "type": "status",
            "phase": "turn_end",
            "turn": 1,
            "reason": {
                "kind": "error",
                "error": {"code": "MISSING_CREDENTIAL", "message": "no API key"},
            },
        },
        {"type": "final", "text": ""},
    ]
    captured = b"".join(capture(json.dumps(line).encode()) for line in lines)
    assert b"tool_result" not in captured and b'"turn"' not in captured
    result = adapter.parse(1, captured, b"dsh: MISSING_CREDENTIAL: no API key")
    assert result.status is InvocationStatus.BLOCKED
    assert result.session_id == "session-1" and result.error_message == "no API key"

    runner_error = json.dumps({"type": "error", "message": "unknown session id"}).encode()
    failed = adapter.parse(1, runner_error, b"")
    assert failed.status is InvocationStatus.FAILED
    assert failed.error_message == "unknown session id"
    incomplete = adapter.parse(0, json.dumps({"type": "final", "text": "partial"}).encode(), b"")
    assert incomplete.status is InvocationStatus.FAILED and incomplete.output == "partial"


def test_zcode_result_requires_terminal_and_preserves_session(tmp_path: Path) -> None:
    adapter = get_adapter("zcode")
    prepared = adapter.prepare(
        InvocationRequest(
            "zcode", "hello", tmp_path, provider_options={"model": "route/model", "effort": "low"}
        )
    )
    payload = json.loads(prepared.stdin or b"{}")
    assert payload["options"] == {"model": "route/model", "effort": "low"}
    assert prepared.session_id == payload["session_id"]
    assert "-I" in prepared.argv
    events = b'{"type":"session","session_id":"sess-known"}\n'
    assert adapter.parse(0, events, b"").status is InvocationStatus.FAILED
    events += b'{"type":"result","session_id":"sess-known","output":"answer","failed":false}\n'
    result = adapter.parse(0, events, b"")
    assert (result.status, result.output, result.session_id) == (
        InvocationStatus.SUCCEEDED,
        "answer",
        "sess-known",
    )
    assert adapter.parse(1, events, b"transport failed").status is InvocationStatus.FAILED


@pytest.mark.parametrize(
    ("adapter", "event", "progress"),
    [
        (CodexAdapter(), {"type": "error", "message": "Reconnecting... 2/5"}, False),
        (
            CodexAdapter(),
            {"type": "item.completed", "item": {"type": "error", "message": "stream"}},
            False,
        ),
        (CodexAdapter(), {"type": "turn.started"}, True),
        (
            CodexAdapter(),
            {"type": "item.started", "item": {"type": "command_execution", "id": "1"}},
            True,
        ),
        (ClaudeAdapter(), {"type": "system", "subtype": "api_retry", "error": "overloaded"}, False),
        (CodeBuddyAdapter(), {"type": "keep_alive"}, False),
        (ClaudeAdapter(), {"type": "stream_event", "event": {"type": "ping"}}, False),
        (CodeBuddyAdapter(), {"type": "rate_limit_event", "rate_limit_info": {}}, False),
        (
            ClaudeAdapter(),
            {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "x"}}},
            True,
        ),
        (ClaudeAdapter(), {"type": "system", "subtype": "status", "status": "requesting"}, True),
        (PiAdapter(), {"type": "agent_end", "willRetry": True}, False),
        (PiAdapter(), {"type": "agent_end", "willRetry": False}, True),
        (
            PiAdapter(),
            {"type": "message_end", "message": {"role": "assistant", "stopReason": "error"}},
            False,
        ),
        (
            PiAdapter(),
            {"type": "message_end", "message": {"role": "assistant", "stopReason": "aborted"}},
            False,
        ),
        (
            PiAdapter(),
            {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop"}},
            True,
        ),
        (PiAdapter(), {"type": "auto_retry_start", "attempt": 1, "delayMs": 2000}, False),
        (PiAdapter(), {"type": "auto_retry_end", "success": False, "attempt": 1}, False),
        (PiAdapter(), {"type": "summarization_retry_scheduled", "attempt": 1}, False),
        (GrokAdapter(), {"type": "text", "data": "hi"}, True),
    ],
)
def test_adapters_decide_which_events_are_substantive_progress(
    adapter: base.ProviderAdapter, event: dict[str, object], progress: bool
) -> None:
    assert adapter.is_progress(event, adapter.activity(event)) is progress
