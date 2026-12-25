# ruff: noqa: E402
from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, Never, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context
from mcp_types import CallToolResult, InputRequiredResult, TextContent

from agentnave import host as agentnave_host


def _no_process(_pid: int) -> Never:
    raise OSError("process ancestry is not read in tests")


# The service reads its host, and what that host excludes, once at import (tool schemas included).
# Inside an AI host (Claude Code, a dispatched CLI) make that read see no host, as in CI, before
# any module below is imported. Tests of detection pass their own readers or set AGENTNAVE_HOST.
agentnave_host.read_process_parent = _no_process
agentnave_host.read_process_argv = _no_process
for _name in ("AGENTNAVE_HOST", "AGENTNAVE_HOST_APP", "AGENTNAVE_EXCLUDED_PROVIDERS"):
    os.environ.pop(_name, None)

from agentnave import mcp_server, processes, t3, t3_cache, t3_recommend
from agentnave.adapters import base, codex
from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.adapters.base import PreparedCommand, UsageQuery
from agentnave.adapters.claude import ClaudeAdapter, print_command
from agentnave.core import InvocationManager
from agentnave.models import InvocationRequest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "claude_tui: run Claude's real interactive helper, not the fakes' print mode"
    )
    config.addinivalue_line(
        "markers", "real_exit_tail: keep the real POSIX exit-tail delay after provider exit"
    )


def _no_questions(_self: ClaudeAdapter, _request: InvocationRequest) -> bool:
    return False


@pytest.fixture(autouse=True)
def claude_over_print(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake Claude CLIs here speak `--print` stream-json, which Claude dispatch no longer uses
    (ADR-0056); the helper's own tests run the interactive path instead (`claude_tui` marker).
    A child process that dispatches to a fake Claude runs fake_cli.CLAUDE_OVER_PRINT."""
    node = cast(pytest.Item, request.node)  # pyright: ignore[reportUnknownMemberType]
    if node.get_closest_marker("claude_tui") is None:
        monkeypatch.setattr(ClaudeAdapter, "prepare", print_command)
        monkeypatch.setattr(ClaudeAdapter, "can_answer_questions", _no_questions)
        monkeypatch.setattr(ClaudeAdapter, "supports_steer", _no_questions)


@pytest.fixture(autouse=True)
def no_spawn_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(InvocationManager, "spawn_interval", (0.0, 0.0))


@pytest.fixture(autouse=True)
def short_exit_tail(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep POSIX post-exit cleanup fast in tests; `real_exit_tail` tests keep the real delay."""
    node = cast(pytest.Item, request.node)  # pyright: ignore[reportUnknownMemberType]
    if node.get_closest_marker("real_exit_tail") is None:
        monkeypatch.setattr(processes, "_EXIT_TAIL_SECONDS", 0.02)


@pytest.fixture(autouse=True)
def no_common_provider_dirs(monkeypatch: pytest.MonkeyPatch) -> None:
    # Never let a test fall back to a real provider CLI installed on this machine.
    monkeypatch.setattr(base, "PROVIDER_BIN_DIRS", ())


@pytest.fixture(autouse=True)
def codex_auto_source(monkeypatch: pytest.MonkeyPatch) -> None:
    # The machine's saved Codex source must not choose which CLI a test finds.
    monkeypatch.setattr(codex, "_source", lambda: None)
    # Bundled CLIs take precedence over even the fake executable on PATH.
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex, "_WINDOWS_DESKTOP_CODEX_PATHS", ())


def _real_home() -> Path:
    """The user's real home, read past any HOME a test sets."""
    if sys.platform == "win32":
        return Path(os.path.expanduser("~"))
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


@pytest.fixture(autouse=True, scope="session")
def isolate_worker_channel() -> Iterator[None]:
    # A fake CLI must never dispatch through the lead running pytest, even after a test
    # calls monkeypatch.undo(). Keep the inherited channel outside the per-test patch.
    with pytest.MonkeyPatch.context() as patch:
        for name in tuple(os.environ):
            if name.startswith("AGENTNAVE_WORKER_"):
                patch.delenv(name)
        yield


@pytest.fixture(autouse=True, scope="session")
def isolate_git_config(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    # Never let the host's system or global Git config (e.g. preinstalled LFS filters on CI
    # images) leak into tests or trigger filter-driver index refreshes. Use an empty file
    # rather than os.devnull so Windows Git never trips on device-path handling.
    empty_config = tmp_path_factory.mktemp("git-config") / "gitconfig"
    empty_config.write_text("", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        patch.setenv("GIT_CONFIG_GLOBAL", str(empty_config))
        yield


@pytest.fixture(autouse=True, scope="session")
def real_bots_root_untouched() -> Iterator[None]:
    """Fail the run when a test (or a process it starts, beyond isolate_bots_root's reach)
    creates the real ~/.agentnave-bots or ~/.agentnave-memory. Nothing in them is removed: a
    person checks them."""
    reals = [_real_home() / name for name in (".agentnave-bots", ".agentnave-memory")]
    existed = {real: real.exists() for real in reals}
    yield
    for real in reals:
        if not existed[real] and real.exists():
            pytest.fail(
                f"The test run created the real {real}; a test or a process it started "
                "wrote outside its temporary directories. Inspect and remove it by hand."
            )


@pytest.fixture(autouse=True)
def isolate_bots_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Never touch the user's real ~/.agentnave-bots or ~/.agentnave-memory during tests.
    from agentnave import bots

    def _bots_root(home: Path | None = None) -> Path:
        return (home if home is not None else tmp_path) / ".agentnave-bots"

    def _memory_root(home: Path | None = None) -> Path:
        return (home if home is not None else tmp_path) / ".agentnave-memory"

    monkeypatch.setattr(bots, "default_bots_root", _bots_root)
    monkeypatch.setattr(bots, "default_memory_root", _memory_root)


FAKE_AGY_ACP = r"""
import json, os, sys

def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

def update(update_type, **fields):
    send(method="session/update", params={"sessionId": sid,
         "update": {"sessionUpdate": update_type, **fields}})

def text(message):
    update("agent_message_chunk", content={"type": "text", "text": message})

def ask(method, **params):
    send(id="prompt", method=method, params={"sessionId": sid, **params})
    reply = json.loads(sys.stdin.readline())
    assert reply["id"] == "prompt"
    return reply["result"]

def config():
    return [{"id": name, "category": name, "currentValue": value, "options": [
        {"value": "gemini-example"} if name == "model" else {"value": value}
    ]} for name, value in values.items()]

if sys.argv[1:] == ["-p", "/usage"]:
    print("Gemini Models\tDaily\t0%\t2099-01-01T00:00:03Z")
    raise SystemExit(0)
assert sys.argv[1] == "acp", sys.argv
# "pid": every process starts its own session, so several fakes can run at once.
sid_mode = os.environ.get("FAKE_AGY_SID", "agy-1")
sid = f"agy-{os.getpid()}" if sid_mode == "pid" else sid_mode
case = os.environ.get("FAKE_AGY_CASE", "")
values = {"model": "gemini-example", "thought_level": "medium", "mode": "default"}
turn = 0
resumed = False
last_plan = {}
if trace := os.environ.get("FAKE_AGY_TRACE"):
    with open(trace, "a", encoding="utf-8") as out:
        out.write(f"{os.getpid()}\n")
for line in sys.stdin:
    req = json.loads(line)
    method, params, rid = req["method"], req["params"], req["id"]
    if method == "initialize":
        assert params["clientInfo"]["name"] == "agentnave"
        assert params["clientCapabilities"]["elicitation"] == {"form": {}}
        send(id=rid, result={"protocolVersion": 1, "agentInfo": {
            "version": "v1.5.0" if case == "old" else "agy_acp_server_1.5.21"}})
    elif method in ("session/new", "session/resume"):
        if case == "auth-stdout":
            print("Open the following link to authenticate... (private)", flush=True)
            continue
        if case == "auth-error":
            send(id=rid, error={"code": -32603, "message": "No browser is available here"})
            continue
        if case == "auth-32000":
            send(id=rid, error={"code": -32000, "message": "Authentication required"})
            continue
        if method == "session/resume":
            if sid_mode == "pid":
                sid = params["sessionId"]
            assert params["sessionId"] == sid
            resumed = True
            text("do not replay")
        send(id=rid, result={"sessionId": sid, "configOptions": config(),
             "models": {"availableModels": [{"modelId": "gemini-example-low"}]}})
    elif method == "session/set_config_option":
        key, value = params["configId"], params["value"]
        if value == "unknown" or (key == "mode" and value not in ("auto", "default", "plan")):
            send(id=rid, error={"code": -32602, "message": "Unknown selection"})
            continue
        if key == "model" and value.endswith("-low"):
            values.update(model=value.removesuffix("-low"), thought_level="low")
        else:
            values[key] = value
        send(id=rid, result={"configOptions": config()})
    elif method == "session/prompt":
        turn += 1
        if case == "permissions":
            send(id="unhandled", method="terminal/create", params={"sessionId": sid})
            unsupported = json.loads(sys.stdin.readline())
            assert unsupported["id"] == "unhandled" and unsupported["error"]["code"] == -32601
            options = [{"kind": kind, "optionId": key} for kind, key in (
                ("allow_once", "once"), ("allow_always", "always"), ("reject_once", "deny")
            )]
            permission = ask("session/request_permission", toolCall={
                "toolCallId": "tool-1", "kind": "execute",
                "rawInput": {"token": "safe-fake-secret"}
            }, options=options)
            question = ask("session/request_permission", toolCall={
                "toolCallId": "interaction_1", "title": "Pick one"
            }, options=[
                {"kind": "allow_always", "optionId": "persist", "name": "Always"},
                {"kind": "allow_once", "optionId": "2", "name": "Blue"},
            ])
            form = ask("elicitation/create", mode="form", requestedSchema={"properties": {
              "q10": {"type": "array", "title": "Pick several", "items": {"oneOf": [
                          {"title": "Red", "const": "r"}, {"title": "Blue", "const": "b"}]}},
              "q10_other": {"type": "string", "title": "Other"},
              "q2": {"title": "Pick color", "oneOf": [{"title": "Blue", "const": "2"}]},
            }})
            deny = ask("session/request_permission", toolCall={"toolCallId": "tool-2"},
                       options=[{"kind": "allow_always", "optionId": "always"}])
            text(json.dumps([permission, question, form, deny]))
        elif case.startswith("background"):
            import pathlib, time
            has_tool = case != "background-wake"
            if has_tool:
                update("tool_call", toolCallId="bg", kind="execute", title="run_command",
                       status="in_progress", rawInput={"IsDaemon": False})
            else:
                inbox = pathlib.Path.home() / ".gemini/antigravity-cli/brain" / sid / ".system_generated/messages"
                inbox.mkdir(parents=True)
                (inbox / "wake.json").write_text(json.dumps({"priority": "MESSAGE_PRIORITY_HIGH"}))
            text("already written")
            update("usage_update")
            if case != "background-before":
                send(id=rid, result={"stopReason": "end_turn"})
            time.sleep(1.3)
            if has_tool:
                update("tool_call_update", toolCallId="bg", status="completed")
                if case == "background-delayed-wake":
                    time.sleep(0.9)
            else:
                (inbox / "read.json").write_text(json.dumps({"wake": True}))
            text("woke up")
            update("usage_update")
            if case != "background-before":
                continue
        elif case == "cancelled":
            send(id=rid, result={"stopReason": "cancelled"})
            continue
        elif case == "stderr-secret":
            print("Authorization: Bearer fake-secret-token-123456", file=sys.stderr, flush=True)
            send(id=rid, result={"stopReason": "refusal"})
            continue
        elif case == "idle-leak":
            if turn == 1 and not resumed:
                text("turn-1-reply")
                send(id=rid, result={"stopReason": "end_turn"})
                import time
                time.sleep(0.85)
                text("stale-turn-1-wake")
                continue
            if resumed and turn == 1:
                text("resumed-clean")
            send(id=rid, result={"stopReason": "end_turn"})
            continue
        elif case == "worker":
            # Runs worker_cli calls named by a `PLAN={...}` line of the prompt (ADR-0146).
            import hashlib, re, subprocess, time
            prompt_text = "".join(block.get("text", "") for block in params["prompt"])
            texts = [prompt_text]
            for line in prompt_text.splitlines():
                if line.startswith("[{"):  # a bot room delivers its entries as JSON
                    try:
                        texts += [entry.get("text", "") for entry in json.loads(line)]
                    except (ValueError, AttributeError):
                        pass
            found = next(filter(None, (re.search(r"^PLAN=(.*)$", t, re.M) for t in texts)), None)
            woken = "<delegated_results>" in prompt_text
            # A wake-up carries results only: it follows the plan of the turn it resumes.
            plan = json.loads(found.group(1)) if found else (last_plan if woken else {})
            last_plan = plan

            def channel(*args):
                proc = subprocess.run(
                    [sys.executable, "-m", "agentnave.collab.worker_cli", *args],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env={**os.environ, "PYTHONUTF8": "1"}, check=False,
                )
                try:
                    return json.loads(proc.stdout)
                except ValueError:
                    return {"raw": proc.stdout, "stderr": proc.stderr}

            calls = [channel(*args) for args in plan.get("woken" if woken else "actions", [])]
            for item in [] if woken else plan.get("dispatch", []):
                calls.append(channel("dispatch", "--target", item["target"], "--kind", "bot",
                                     "--prompt", "PLAN=" + json.dumps(item.get("plan", {}))))
            time.sleep(plan.get("sleep", 0))
            text(json.dumps({
                "pid": os.getpid(), "turn": turn, "woken": woken, "sid": sid,
                "dropbox": os.path.basename(os.environ.get("AGENTNAVE_WORKER_DROPBOX", "")),
                "env": sorted(k for k in os.environ if k.startswith("AGENTNAVE_WORKER_")),
                # Never echo the credential itself: a fingerprint is enough to tell tokens apart.
                "auth": (hashlib.sha256(auth.encode()).hexdigest()[:16]
                         if (auth := os.environ.get("AGENTNAVE_WORKER_AUTH", "")) else ""),
                "calls": calls,
            }))
        elif case == "request-burst":
            for idx in range(150):
                send(id=f"burst-{idx}", method="terminal/create", params={"sessionId": sid})
            for _ in range(150):
                reply = json.loads(sys.stdin.readline())
                assert reply["error"]["code"] == -32601
            text("burst-ok")
        elif case == "sqlite-error":
            import pathlib, sqlite3
            database = pathlib.Path.home() / ".gemini/antigravity-cli/conversations" / f"{sid}.db"
            database.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(database) as db:
                db.execute("CREATE TABLE IF NOT EXISTS steps(idx INTEGER PRIMARY KEY, step_type, step_payload)")
                db.execute("INSERT INTO steps VALUES (NULL, 17, ?)", (
                    b"Error 429, Message: exhausted, Status: RESOURCE_EXHAUSTED quotaResetDelay:12m ]",
                ))
            text("upstream failure shown as text")
        elif case != "no-reply":
            text(json.dumps({"cwd": os.getcwd(), "argv": sys.argv[1:],
                             "options": values, "turn": turn}))
        send(id=rid, result={"stopReason": "end_turn"})
    else:
        send(id=rid, error={"code": -32601, "message": "Method not found"})
"""


@pytest.fixture
def fake_agy() -> str:
    return FAKE_AGY_ACP


@pytest.fixture
def agy_tui_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Frozen PTY/ConPTY coverage explicitly launches the retired helper."""
    import sys

    prepare = AntigravityAdapter.prepare
    usage = AntigravityAdapter.usage_query

    def tui(self: AntigravityAdapter, request: InvocationRequest) -> PreparedCommand:
        command = prepare(self, request)
        argv = [sys.executable, "-I", "-m", "agentnave.agy_tui", "--agy", self.executable_path()]
        if request.session_id:
            argv.extend(("--conversation", request.session_id))
        argv.extend(("--", "--dangerously-skip-permissions=true"))
        return replace(
            command,
            argv=tuple(argv),
            keep_stdin_open=False,
            keep_alive=False,
            temp_dir_env="AGENTNAVE_AGY_TMP" if os.name == "nt" else None,
            unkept=None,
        )

    def quota(self: AntigravityAdapter, model: str | None) -> UsageQuery | None:
        query = usage(self, model)
        assert query is not None
        return replace(
            query,
            argv=(
                sys.executable,
                "-I",
                "-m",
                "agentnave.agy_tui",
                "--usage",
                "--agy",
                self.executable_path(),
            ),
            timeout=45.0,
        )

    def no_steer(_self: AntigravityAdapter, _request: InvocationRequest) -> bool:
        return False

    monkeypatch.setattr(AntigravityAdapter, "prepare", tui)
    monkeypatch.setattr(AntigravityAdapter, "usage_query", quota)
    monkeypatch.setattr(AntigravityAdapter, "supports_steer", no_steer)


@pytest.fixture(autouse=True)
def manager_chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Dispatch and inbox receiving need a boss chat identity; tests run as one injected chat.
    monkeypatch.setenv("AGENTNAVE_HOST_SESSION_ID", "test-chat")
    # Running the suite inside Claude Code must not hand tests that chat's native identity.
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    # Nor the configuration directory it runs under: it decides which account the host is.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # Nor, inside any host or dispatched CLI, its connection identity and real data root: a
    # relay under test would otherwise leave receipts and faults in ~/.agentnave.
    for name in (
        "AGENTNAVE_HOST",
        "AGENTNAVE_HOST_APP",
        "AGENTNAVE_DISPATCHED",
        "AGENTNAVE_EXCLUDED_PROVIDERS",
        "AGENTNAVE_TRAY_PRIVATE_CLIENT",
        "AGENTNAVE_PREVIEW",
        "CLAUDE_CODE_ENTRYPOINT",
    ):
        monkeypatch.delenv(name, raising=False)
    for name in [key for key in os.environ if key.upper().startswith("T3CODE_")]:
        monkeypatch.delenv(name, raising=False)
    t3.reset_t3_mode_cache()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "agentnave-data"))

    # Model lists come from the test's own directories, never this machine's Codex or T3.
    def codex_home(cwd: Path) -> Path:
        return tmp_path / "codex-home"

    def t3_models(instance: str) -> t3_cache.InstanceModels | None:
        home = Path(os.environ.get("T3CODE_HOME") or tmp_path / "t3-home")
        return t3_cache.instance_models(instance, home=home)

    monkeypatch.setattr(codex, "model_list_home", codex_home)
    monkeypatch.setattr(t3_recommend, "instance_models", t3_models)


@pytest.fixture(autouse=True)
def check_mcp_reply_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check every successful in-process tool reply against the internal result model."""
    from agentnave import mcp_runtime, t3_seats

    server = mcp_server.mcp
    call_tool = server.call_tool
    validators: dict[str, Validator] = {}
    t3_validators: dict[str, Validator] = {}

    async def checked_call(
        name: str,
        arguments: dict[str, Any],
        context: Context[mcp_server.Runtime, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        result = await call_tool(name, arguments, context)
        if isinstance(result, CallToolResult) and not result.is_error:
            if (
                name in ("recommend_seat", "list_members")
                and t3_seats.t3_call_state(mcp_runtime.HOST)[0] is not None
            ):
                if name not in t3_validators:
                    from agentnave.t3_mcp import T3_LIST_MEMBERS_TOOL, T3_RECOMMEND_SEAT_TOOL

                    tool = (
                        T3_RECOMMEND_SEAT_TOOL if name == "recommend_seat" else T3_LIST_MEMBERS_TOOL
                    )
                    schema = tool.output_schema
                    assert schema is not None
                    t3_validators[name] = Draft202012Validator(schema)
                t3_validators[name].validate(result.structured_content)
            else:
                if not validators:
                    # Include list_invocations, hidden from agents but called by the relay.
                    for tool in await MCPServer.list_tools(server):
                        assert tool.output_schema is not None
                        validators[tool.name] = Draft202012Validator(tool.output_schema)
                validators[name].validate(result.structured_content)
            assert len(result.content) == 1
            text = result.content[0]
            assert isinstance(text, TextContent)
            assert json.loads(text.text) == result.structured_content
        return result

    monkeypatch.setattr(server, "call_tool", checked_call)


def write_group_seats(path: Path, config: dict[str, Any]) -> None:
    """Write test bindings by group and difficulty, with the host settings in a separate file."""
    from agentnave.orchestration_roles import role_catalog

    host = config.copy()
    cards: list[dict[str, Any]] = list(host.pop("custom_seats", []))
    catalog: dict[str, Any] = {"version": 1, "seats": cards}
    if (enabled := host.pop("enabled_roles", None)) is not None:
        catalog["enabled_roles"] = enabled
    for group in role_catalog():
        for difficulty, choice in host.pop(group.group, {}).items():
            cards.append(
                dict(
                    id=f"{group.seat_prefix}-{difficulty}",
                    kind=group.group,
                    role=group.name_zh,
                    description=group.scope_zh,
                    access=group.access,
                    difficulty=difficulty,
                    **choice,
                )
            )
    if image := host.pop("image_generation", None):
        cards.append(
            dict(
                id="image-generator",
                kind="image",
                role="生图",
                description="生成图片",
                access="write",
                **image,
            )
        )
    path.write_text(json.dumps(host))
    path.with_name("seats.json").write_text(json.dumps(catalog))


@pytest.fixture
def t3_main_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    """These simulated T3 threads have no enclosing Claude CLI, regardless of the test runner."""

    def no_second_claude(*_args: object) -> bool:
        return False

    monkeypatch.setattr("agentnave.t3._has_second_claude_ancestor", no_second_claude)
