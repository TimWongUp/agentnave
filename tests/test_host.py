from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

import pytest

from agentnave import process_info
from agentnave.process_info import _ProcessInfo  # pyright: ignore[reportPrivateUsage]


def test_session_copied_between_project_folders_reads_the_live_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.host import Host
    from agentnave.native_sessions import session_file, session_model

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    session = "01a14d5a-d23d-7263-b50d-ca6b5ac429dd"

    def transcript(project: str, model: str, modified: int) -> Path:
        path = tmp_path / "projects" / project / f"{session}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": "2026-01-01T00:00:00Z",
                    "message": {"model": model},
                }
            )
            + "\n"
        )
        os.utime(path, (modified, modified))
        return path

    transcript("a-stale-worktree", "stale-model", 1_000)
    live = transcript("main", "live-model", 2_000)
    transcript("z-stale-worktree", "other-stale-model", 1_500)

    assert session_model(Host("claude"), session) == "live-model"
    assert session_file(Host("claude"), session) == live


def test_session_file_finds_each_kind_of_host_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.host import Host
    from agentnave.native_sessions import boss_key, session_file, shared_session_id

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "dsh"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))

    session = "session-0123456789abcdef0123456789abcdef0123"
    old = tmp_path / "dsh/sessions/--work--" / session / "session.jsonl"
    new = old.with_name("session.v4.jsonl.zstd")
    old.parent.mkdir(parents=True)
    old.write_text("")
    os.utime(old, (1, 1))
    new.write_text("")
    assert session_file(Host("deepseek"), session) == new

    native = "0123abcd-0000-4000-8000-000000000000"
    transcript = (
        tmp_path / ".gemini/antigravity-cli/brain" / native
        / ".system_generated/logs/transcript_full.jsonl"
    )  # fmt: skip
    transcript.parent.mkdir(parents=True)
    transcript.write_text("")
    assert session_file(Host("antigravity"), native) == transcript

    database = tmp_path / "hermes/state.db"
    database.parent.mkdir()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE sessions (id TEXT, model TEXT)")
        db.execute("INSERT INTO sessions VALUES ('chat', 'base-model')")
    assert session_file(Host("hermes"), "chat") == database
    assert session_file(Host("hermes"), "absent") is None
    assert shared_session_id("hermes", boss_key("hermes", "chat")) == "chat"
    assert shared_session_id("hermes", boss_key("hermes", "absent")) is None

    from agentnave import native_sessions
    from agentnave.native_sessions import session_model

    profile_chat = "local-" + "b" * 64
    profile_db = tmp_path / "hermes/profiles/work/state.db"
    profile_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(profile_db)) as db, db:
        db.execute("CREATE TABLE sessions (id TEXT, model TEXT)")
        db.execute("INSERT INTO sessions VALUES (?, 'profile-model')", (profile_chat,))
    active = tmp_path / "hermes/active_profile"
    active.write_text("\ufeffwork\n", encoding="utf-8")
    assert session_file(Host("hermes"), profile_chat) == profile_db
    assert session_model(Host("hermes"), profile_chat) == "profile-model"
    assert shared_session_id("hermes", boss_key("hermes", profile_chat)) == profile_chat
    for ignored in ("default", "Work", "_work", "a" * 65):
        active.write_text(ignored, encoding="utf-8")
        assert session_file(Host("hermes"), "chat") == database
    active.write_text("work", encoding="utf-8")
    deleted = tmp_path / "hermes/profiles/.deleted/work"
    deleted.parent.mkdir(parents=True)
    deleted.write_text("", encoding="utf-8")
    assert session_file(Host("hermes"), "chat") == database
    deleted.unlink()
    monkeypatch.setenv("HERMES_HOME", str(profile_db.parent))
    (profile_db.parent / "active_profile").write_text("nested", encoding="utf-8")
    (profile_db.parent / "profiles/nested").mkdir(parents=True)
    assert session_file(Host("hermes"), profile_chat) == profile_db

    monkeypatch.delenv("HERMES_HOME")
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(native_sessions.sys, "platform", "win32")
    local_root = tmp_path / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local_root))
    dot_db = tmp_path / ".hermes/state.db"
    dot_db.parent.mkdir()
    with closing(sqlite3.connect(dot_db)) as db, db:
        db.execute("CREATE TABLE sessions (id TEXT)")
        db.execute("INSERT INTO sessions VALUES ('dot-chat')")
    assert session_file(Host("hermes"), "dot-chat") == dot_db
    win_db = local_root / "hermes/state.db"
    win_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(win_db)) as db, db:
        db.execute("CREATE TABLE sessions (id TEXT)")
        db.execute("INSERT INTO sessions VALUES ('win-chat')")
    assert session_file(Host("hermes"), "win-chat") == win_db


def test_native_session_model_uses_exact_chat_latest_turn_not_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.host import Host
    from agentnave.native_sessions import session_model

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    session = "01a14d5a-d23d-7263-b50d-ca6b5ac429dd"
    folder = tmp_path / "sessions" / "2026" / "10" / "18"
    folder.mkdir(parents=True)
    path = folder / f"rollout-2026-10-18T01-00-00-{session}.jsonl"

    def turn(model: str, timestamp: str) -> str:
        return (
            json.dumps(
                {"type": "turn_context", "timestamp": timestamp, "payload": {"model": model}}
            )
            + "\n"
        )

    path.write_text(
        turn("old-model", "2026-01-01T00:00:00Z")
        + turn("current-model", "2026-01-01T01:00:00Z")
        # Generated images make single transcript lines larger than the line limit.
        + json.dumps({"type": "event_msg", "image": "x" * 3_000_000})
        + "\n"
        + turn("future-model", "2999-01-01T00:00:00Z")
        + '{"partial":'
    )
    (tmp_path / "config.toml").write_text('model = "wrong-default"')
    assert session_model(Host("codex"), session) == "current-model"
    resumed = folder / f"rollout-2026-10-18T02-00-00-{session}_01a1b682-d8cf-7600-a78c-dd6817238297.jsonl"  # fmt: skip
    resumed.write_text(turn("resumed-model", "2026-01-01T02:00:00Z"))
    os.utime(path, (1, 1))
    from agentnave.native_sessions import session_file

    assert session_file(Host("codex"), session) == resumed
    assert session_model(Host("codex"), session) == "resumed-model"
    from datetime import UTC, datetime

    from agentnave.native_sessions import _lines_from_end  # pyright: ignore[reportPrivateUsage]

    lines = tmp_path / "lines.txt"
    lines.write_bytes(b"old\n" + b"x" * 9 + b"\nnew\n")
    for chunk in (3, 4, 64):
        assert list(_lines_from_end(lines, chunk=chunk, longest=8)) == [b"new", b"old"]
        assert list(_lines_from_end(lines, chunk=chunk, longest=9)) == [b"new", b"x" * 9, b"old"]

    assert session_model(Host("codex"), session, since=datetime(2026, 2, 1, tzinfo=UTC)) is None
    assert session_model(Host("codex"), "01a14d5a-d23d-7263-b50d-ca6b5ac429de") is None
    assert session_model(Host("codex"), "../" + session) is None
    assert session_model(Host("grok"), session) is None
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    claude = tmp_path / "projects" / "project" / f"{session}.jsonl"
    claude.parent.mkdir(parents=True)
    claude.write_text(
        json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-01-01T00:00:00Z",
                "message": {"model": "claude-main"},
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-01-01T01:00:00Z",
                "parent_tool_use_id": "tool-1",
                "message": {"model": "child"},
            }
        )
    )
    assert session_model(Host("claude"), session) == "claude-main"
    # Without an argument or injected ID, Claude Code's own session ID names the boss chat.
    from agentnave.host import host_session_id

    monkeypatch.delenv("AGENTNAVE_HOST_SESSION_ID")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
    assert session_model(Host("claude"), host_session_id(Host("claude"))) == "claude-main"
    assert host_session_id(Host("codex")) is None
    monkeypatch.setenv("AGENTNAVE_HOST_SESSION_ID", "injected")
    assert host_session_id(Host("claude")) == "injected"

    # Pi, Grok, Antigravity and Hermes keep their own records under the IDs their shells expose.
    import sqlite3

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))
    pi = tmp_path / "pi" / "sessions" / "--project--" / f"2026-01-01T00-00-00-000Z_{session}.jsonl"
    pi.parent.mkdir(parents=True)
    pi.write_text(
        json.dumps(
            {
                "type": "message",
                "timestamp": "2026-01-01T00:00:00Z",
                "message": {"role": "assistant", "model": "zcode/GLM-5.3", "responseModel": "glm"},
            }
        )
    )
    assert session_model(Host("pi"), session) == "glm"
    monkeypatch.setenv("CODEBUDDY_CONFIG_DIR", str(tmp_path / "codebuddy"))
    monkeypatch.delenv("WORKBUDDY_CONFIG_DIR", raising=False)
    buddy = tmp_path / "codebuddy" / "projects" / "project" / f"{session}.jsonl"
    buddy.parent.mkdir(parents=True)
    line = {"type": "message", "role": "assistant", "timestamp": 1767225600000}
    buddy.write_text(json.dumps(line | {"providerData": {"model": "glm-5.3-flash"}}))
    assert session_model(Host("codebuddy"), session) == "glm-5.3-flash"
    assert session_model(Host("workbuddy"), session) is None
    # WorkBuddy reads WORKBUDDY_CONFIG_DIR rather than CODEBUDDY_CONFIG_DIR.
    monkeypatch.setenv("WORKBUDDY_CONFIG_DIR", str(tmp_path / "workbuddy"))
    workbuddy = tmp_path / "workbuddy" / "projects" / "project" / f"{session}.jsonl"
    workbuddy.parent.mkdir(parents=True)
    workbuddy.write_text(json.dumps(line | {"providerData": {"model": "glm-5.3-flash"}}))
    assert session_file(Host("workbuddy"), session) == workbuddy
    assert session_model(Host("workbuddy"), session) == "glm-5.3-flash"
    # Mid-turn rows have no role: reasoning and function calls already name the model.
    running = "01a14d5a-d23d-7263-b50d-ca6b5ac429df"
    (workbuddy.parent / f"{running}.jsonl").write_text(
        json.dumps(
            {
                "type": "reasoning",
                "timestamp": 1767225600000,
                "providerData": {"model": "glm-5.3-mid-turn"},
            }
        )
        + "\n"
        + json.dumps({"type": "function_call", "timestamp": 1767225600000, "providerData": {}})
    )
    assert session_model(Host("workbuddy"), running) == "glm-5.3-mid-turn"
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok"))
    grok = tmp_path / "grok" / "sessions" / "%2Fproject" / session / "chat_history.jsonl"
    grok.parent.mkdir(parents=True)
    grok.write_text(json.dumps({"type": "assistant", "model_id": "grok-build"}) + "\n{}")
    assert session_model(Host("grok"), session) == "grok-build"
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    agy = tmp_path / ".gemini" / "antigravity-cli" / "conversations" / f"{session}.db"
    agy.parent.mkdir(parents=True)
    model = b"gemini-high"
    step = b"\xe2\x01" + bytes([len(model)]) + model  # field 28 inside field 3
    with sqlite3.connect(agy) as db:
        db.execute("CREATE TABLE gen_metadata (idx integer, data blob)")
        db.executemany(
            "INSERT INTO gen_metadata VALUES (?, ?)",
            [(0, b"\x1a" + bytes([len(step)]) + step), (1, b"\x0a\x02no")],
        )
    db.close()
    assert session_model(Host("antigravity"), session) == "gemini-high"
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    (tmp_path / "hermes").mkdir()
    hermes = "20261015_160609_65ab47af"
    with sqlite3.connect(tmp_path / "hermes" / "state.db") as db:
        db.execute("CREATE TABLE sessions (id text, model text)")
        db.execute("INSERT INTO sessions VALUES (?, ?)", (hermes, "deepseek-flash"))
        db.execute("INSERT INTO sessions VALUES (?, ?)", ("local-" + "a" * 64, "cli-model"))
    db.close()
    assert session_model(Host("hermes"), hermes) == "deepseek-flash"
    assert session_model(Host("hermes"), "local-" + "a" * 64) == "cli-model"
    assert session_model(Host("hermes"), "../state") is None
    # Mid-turn the session row still names the last turn's model; the API calls name this one.
    with sqlite3.connect(tmp_path / "hermes" / "state.db") as db:
        db.execute("CREATE TABLE session_model_usage (session_id, model, task, last_seen)")
        db.executemany(
            "INSERT INTO session_model_usage VALUES (?, ?, ?, ?)",
            [
                (hermes, "deepseek-flash", "", 1.0),
                (hermes, "gemini-flash", "", 2.0),
                (hermes, "aux-model", "title_generation", 3.0),
                ("other", "other-model", "", 4.0),
            ],
        )
    db.close()
    assert session_model(Host("hermes"), hermes) == "gemini-flash"
    # A relative HERMES_HOME has no file URI; it reads as unknown instead of failing the call.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HERMES_HOME", "hermes")
    assert session_model(Host("hermes"), hermes) is None
    # Malformed protobuf ends the scan instead of growing one varint without bound.
    from agentnave.native_sessions import _proto_fields  # pyright: ignore[reportPrivateUsage]

    assert list(_proto_fields(b"\xff" * 100_000)) == []


def test_native_session_model_and_effort_reads_real_effort_without_guessing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.host import Host
    from agentnave.native_sessions import session_model_and_effort

    session = "01a14d5a-d23d-7263-b50d-ca6b5ac429dd"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    claude = tmp_path / "claude" / "projects" / "p" / f"{session}.jsonl"
    claude.parent.mkdir(parents=True)
    claude.write_text(
        json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-01-01T00:00:00Z",
                "effort": "high",
                "message": {"model": "claude-opus-4-6"},
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-01-01T00:05:00Z",
                "parent_tool_use_id": "sub-1",
                "effort": "low",
                "message": {"model": "claude-haiku"},
            }
        ),
        encoding="utf-8",
    )
    assert session_model_and_effort(Host("claude"), session) == ("claude-opus-4-6", "high")

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    codex = tmp_path / "codex" / "sessions" / "2026" / "01" / "01" / f"rollout-1-{session}.jsonl"
    codex.parent.mkdir(parents=True)
    codex.write_text(
        json.dumps(
            {
                "type": "turn_context",
                "timestamp": "2026-01-01T00:00:00Z",
                "payload": {"model": "gpt-5.4", "effort": "medium"},
            }
        ),
        encoding="utf-8",
    )
    assert session_model_and_effort(Host("codex"), session) == ("gpt-5.4", "medium")

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))
    pi = tmp_path / "pi" / "sessions" / "--proj--" / f"2026-01-01T00-00-00-000Z_{session}.jsonl"
    pi.parent.mkdir(parents=True)
    pi.write_text(
        json.dumps(
            {
                "type": "message",
                "timestamp": "2026-01-01T00:00:00Z",
                "message": {
                    "role": "assistant",
                    "model": "gemini-helium",
                    "thinkingLevel": "xhigh",
                },
            }
        ),
        encoding="utf-8",
    )
    assert session_model_and_effort(Host("pi"), session) == ("gemini-helium", "xhigh")

    # Hosts without a real recorded effort return None instead of guessing a default.
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok"))
    grok = tmp_path / "grok" / "sessions" / "proj" / session / "chat_history.jsonl"
    grok.parent.mkdir(parents=True)
    grok.write_text(json.dumps({"type": "assistant", "model_id": "grok-build"}), encoding="utf-8")
    assert session_model_and_effort(Host("grok"), session) == ("grok-build", None)


def test_host_env_priority_validation_and_windows_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentnave import host

    monkeypatch.delenv("AGENTNAVE_HOST", raising=False)
    monkeypatch.delenv("AGENTNAVE_HOST_APP", raising=False)
    monkeypatch.setattr(host.sys, "platform", "win32")
    assert host.detect_host() == host.Host()
    for name, provider in (
        ("codex", "codex"),
        ("workbuddy", "codebuddy"),
        ("deepseek", "deepseek"),
        ("opencode", "opencode"),
        ("hermes", None),
    ):
        monkeypatch.setenv("AGENTNAVE_HOST", name)
        identified = host.detect_host()
        assert identified.name == name and identified.source == "env"
        assert identified.provider == provider
    monkeypatch.setenv("AGENTNAVE_HOST", "codex")
    monkeypatch.setenv("AGENTNAVE_HOST_APP", "codex@work")
    assert host.detect_host() == host.Host("codex", "env", "codex@work")
    for value in ("unknown", "", "CODEX", "gemini", "devin"):
        monkeypatch.setenv("AGENTNAVE_HOST", value)
        with pytest.raises(ValueError, match="Unknown AGENTNAVE_HOST"):
            host.detect_host()


def test_retired_host_history_still_loads() -> None:
    from agentnave.store import Conversation

    for retired in ("opencode", "gemini"):
        saved = {"id": "c", "title": "t", "kind": "task", "host": retired}
        assert Conversation.model_validate(saved).host == retired


def test_host_parent_matching_scripts_boundaries_and_unreadable_argv() -> None:
    from agentnave.host import Host, _detect_parent  # pyright: ignore[reportPrivateUsage]

    parents = {80: 70, 70: 60, 60: 50, 50: 40, 40: 1}
    table: dict[int, tuple[str, ...]] = {
        80: ("/usr/bin/python3.12", "/venv/bin/agentnave-studio-mcp"),
        70: ("/bin/zsh",),
        60: ("/usr/bin/env",),
        50: ("/usr/bin/node", "/pkg/server.js"),
        40: ("/Applications/WorkBuddy.app/Contents/MacOS/Electron",),
    }
    assert _detect_parent(80, parents.__getitem__, table.__getitem__) == Host("workbuddy", "parent")
    for executable, name in (
        ("/usr/bin/codex", "codex"),
        ("claude", "claude"),
        ("codebuddy", "codebuddy"),
        ("grok", "grok"),
        ("agy", "antigravity"),
        ("pi", "pi"),
        ("dsh", "deepseek"),
        ("hermes", "hermes"),
        ("/Applications/Codex.app/Contents/MacOS/Electron", "codex"),
        ("/Applications/Claude.app/Contents/MacOS/Claude", "claude"),
        ("/Applications/Antigravity.app/Contents/MacOS/Electron", "antigravity"),
        ("/Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness", "deepseek"),
        ("/Users/test/.local/share/claude/versions/2.1.295", "claude"),
    ):
        table[40] = (executable,)
        assert _detect_parent(80, parents.__getitem__, table.__getitem__).name == name
    table[40] = ("/Applications/Antigravity.app/Contents/MacOS/Electron",)
    for interpreter, script, expected in (
        ("node", "/pkg/codebuddy.js", "codebuddy"),
        ("bun", "/pkg/pi.mjs", "pi"),
        ("python", "/pkg/hermes.py", "hermes"),
        ("deno", "/pkg/grok.cjs", "grok"),
        ("uvx", "hermes", "hermes"),
        ("npx", "codebuddy", "codebuddy"),
    ):
        table[50] = (interpreter, "--quiet", script, "prompt mentions claude")
        assert _detect_parent(80, parents.__getitem__, table.__getitem__).name == expected
    # An unrecognized non-wrapper is a boundary, even with an outer GUI host.
    table[50] = ("custom-cli", "codex")
    assert _detect_parent(80, parents.__getitem__, table.__getitem__) == Host()
    table[50] = ("node", "other.js", "codex")
    table[40] = ("custom-cli",)
    assert _detect_parent(80, parents.__getitem__, table.__getitem__) == Host()
    assert (
        _detect_parent(100, lambda p: p - 1, lambda p: ("codex",) if p == 68 else ("sh",)) == Host()
    )
    assert _detect_parent(20, lambda _: 20, lambda _: ("sh",)) == Host()

    def argv(pid: int) -> Sequence[str]:
        if pid == 80:
            raise PermissionError("unreadable argv")
        return ("codebuddy",)

    assert _detect_parent(80, parents.__getitem__, argv) == Host("codebuddy", "parent")

    def denied_parent(_pid: int) -> int:
        raise PermissionError("unreadable parent")

    assert _detect_parent(80, denied_parent, argv) == Host()


def test_macos_info_reads_privileged_ancestors() -> None:
    if sys.platform != "darwin":
        pytest.skip("macOS proc_pidinfo flavors")
    # Root-owned processes (launchd, a Terminal `login`) deny full BSD info to us. Their ppid
    # must still be readable for best-effort host identification.
    assert process_info._macos_info(1).ppid == 0  # pyright: ignore[reportPrivateUsage]
    own = process_info._macos_info(os.getpid())  # pyright: ignore[reportPrivateUsage]
    assert own == _ProcessInfo(os.getppid())


def test_zcode_reads_only_native_assistant_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from agentnave.host import Host, _match  # pyright: ignore[reportPrivateUsage]
    from agentnave.native_sessions import session_model  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    database = tmp_path / ".zcode/cli/db/db.sqlite"
    database.parent.mkdir(parents=True)
    session = "sess_11111111-1111-4111-8111-111111111111"
    with sqlite3.connect(database) as db:
        db.execute(
            "CREATE TABLE message (session_id TEXT, time_created INTEGER, sequence INTEGER, data TEXT)"
        )
        for sid, role, model, sequence in [
            (session, "assistant", "actual", 1),
            (session, "user", "requested", 2),
            ("other", "assistant", "other", 3),
            ("session_0123456789abcdef0123456789abcdef", "assistant", "desktop-model", 4),
        ]:
            db.execute(
                "INSERT INTO message VALUES (?, 1000, ?, ?)",
                (sid, sequence, json.dumps({"role": role, "modelId": model})),
            )
    assert session_model(Host("zcode"), session) == "actual"
    assert (
        session_model(Host("zcode"), "session_0123456789abcdef0123456789abcdef") == "desktop-model"
    )
    assert session_model(Host("zcode"), "../bad") is None
    assert _match("/Applications/ZCode.app/Contents/MacOS/ZCode") == "zcode"


def test_t3_mode_detection_rules_ancestors_platform_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import t3
    from agentnave.host import Host

    claude = Host("claude", "env")
    codex = Host("codex", "env")
    t3_claude_env = {
        "CLAUDE_CODE_ENTRYPOINT": "t3-code",
        "T3CODE_THREAD_ID": "thread-main-1",
    }
    single_claude_parents = {40: 30, 30: 20, 20: 10, 10: 1}
    single_claude_argv: dict[int, tuple[str, ...]] = {
        40: ("/usr/bin/python3.12", "-P", "-c", "relay"),
        30: ("/Users/test/.local/share/claude/versions/2.1.295",),
        20: ("/usr/bin/node", "/Applications/T3 Code.app/Contents/Resources/bin.mjs"),
        10: ("/Applications/T3 Code.app/Contents/MacOS/T3 Code",),
    }

    # Claude main & child threads.
    assert (
        t3.detect_t3_mode(
            claude,
            env=t3_claude_env,
            parent_pid=40,
            read_parent=single_claude_parents.__getitem__,
            read_argv=single_claude_argv.__getitem__,
            platform="darwin",
        )
        == "main"
    )
    assert (
        t3.detect_t3_mode(
            claude,
            env={
                "CLAUDE_CODE_ENTRYPOINT": "t3-code",
                "T3CODE_THREAD_ID": "thread:delegated-task:abc",
            },
            parent_pid=40,
            read_parent=single_claude_parents.__getitem__,
            read_argv=single_claude_argv.__getitem__,
            platform="darwin",
        )
        == "child"
    )

    # Missing/blank T3CODE_THREAD_ID or wrong Claude entrypoint -> none.
    for bad_env in (
        {"CLAUDE_CODE_ENTRYPOINT": "t3-code"},
        {"CLAUDE_CODE_ENTRYPOINT": "t3-code", "T3CODE_THREAD_ID": "   "},
        {"CLAUDE_CODE_ENTRYPOINT": "cli", "T3CODE_THREAD_ID": "thread-1"},
        {"T3CODE_THREAD_ID": "thread-1"},
    ):
        assert (
            t3.detect_t3_mode(
                claude,
                env=bad_env,
                parent_pid=40,
                read_parent=single_claude_parents.__getitem__,
                read_argv=single_claude_argv.__getitem__,
                platform="darwin",
            )
            == "none"
        )

    # Nested `claude -p` even across a non-wrapper process in between -> none.
    nested_parents = {60: 50, 50: 40, 40: 30, 30: 20, 20: 1}
    nested_argv: dict[int, tuple[str, ...]] = {
        60: ("/usr/bin/python3.12", "relay"),
        50: ("/usr/local/bin/claude", "-p", "nested"),
        40: ("/usr/local/bin/custom-runner",),  # non-wrapper: scan must keep walking past this
        30: ("/bin/zsh",),
        20: ("/usr/bin/node", "/pkg/claude.js"),
    }
    assert (
        t3.detect_t3_mode(
            claude,
            env=t3_claude_env,
            parent_pid=60,
            read_parent=nested_parents.__getitem__,
            read_argv=nested_argv.__getitem__,
            platform="darwin",
        )
        == "none"
    )

    # Nested inside a delegated child thread it stays a child.
    assert (
        t3.detect_t3_mode(
            claude,
            env={**t3_claude_env, "T3CODE_THREAD_ID": "thread:delegated-task:abc"},
            parent_pid=60,
            read_parent=nested_parents.__getitem__,
            read_argv=nested_argv.__getitem__,
            platform="darwin",
        )
        == "child"
    )

    # Windows skips ancestor scanning (accepts rare nested false positive per ADR-0121).
    assert (
        t3.detect_t3_mode(
            claude,
            env=t3_claude_env,
            parent_pid=60,
            read_parent=nested_parents.__getitem__,
            read_argv=nested_argv.__getitem__,
            platform="win32",
        )
        == "main"
    )

    # Ancestor read failure stops scanning and decides from what was already seen.
    def failing_argv(pid: int) -> Sequence[str]:
        if pid == 40:
            raise PermissionError("denied")
        return nested_argv[pid]

    assert (
        t3.detect_t3_mode(
            claude,
            env=t3_claude_env,
            parent_pid=60,
            read_parent=nested_parents.__getitem__,
            read_argv=failing_argv,
            platform="darwin",
        )
        == "main"
    )

    # Cycle and depth limit (32) do not loop and stop safely.
    assert (
        t3.detect_t3_mode(
            claude,
            env=t3_claude_env,
            parent_pid=20,
            read_parent=lambda _: 20,
            read_argv=lambda _: ("/bin/sh",),
            platform="darwin",
        )
        == "main"
    )
    # Second claude beyond 32 levels is not reached.
    assert (
        t3.detect_t3_mode(
            claude,
            env=t3_claude_env,
            parent_pid=100,
            read_parent=lambda p: p - 1,
            read_argv=lambda p: ("claude",) if p in (99, 60) else ("sh",),
            platform="darwin",
        )
        == "main"
    )

    # Codex only checks T3CODE_THREAD_ID (no entrypoint or ancestor check).
    assert t3.detect_t3_mode(codex, env={"T3CODE_THREAD_ID": "thread-1"}) == "main"
    assert t3.detect_t3_mode(codex, env={"T3CODE_THREAD_ID": "thread:delegated-task:x"}) == "child"
    assert t3.detect_t3_mode(codex, env={"T3CODE_THREAD_ID": "  "}) == "none"
    assert t3.detect_t3_mode(codex, env={}) == "none"

    # Antigravity (`agy acp`) follows the Codex rule.
    agy = Host("antigravity", "env")
    assert t3.detect_t3_mode(agy, env={"T3CODE_THREAD_ID": "thread-1"}) == "main"
    assert t3.detect_t3_mode(agy, env={"T3CODE_THREAD_ID": "thread:delegated-task:x"}) == "child"
    assert t3.detect_t3_mode(agy, env={}) == "none"

    # CodeBuddy (`--acp`) and Pi follow the Codex rule.
    buddy = Host("codebuddy", "env")
    assert t3.detect_t3_mode(buddy, env={"T3CODE_THREAD_ID": "thread-1"}) == "main"
    assert t3.detect_t3_mode(buddy, env={"T3CODE_THREAD_ID": "thread:delegated-task:x"}) == "child"
    assert t3.detect_t3_mode(buddy, env={}) == "none"

    pi = Host("pi", "env")
    assert t3.detect_t3_mode(pi, env={"T3CODE_THREAD_ID": "thread-1"}) == "main"
    assert t3.detect_t3_mode(pi, env={"T3CODE_THREAD_ID": "thread:delegated-task:x"}) == "child"
    assert t3.detect_t3_mode(pi, env={}) == "none"

    # Cross-machine peer-boss and top-level `mcp:launch:*` threads intentionally resolve to
    # "main" across all recognized T3 hosts without consulting T3 SQLite (Issue #724).
    launch_tid = "mcp:launch:11111111-2222-3333-4444-555555555555"
    assert t3.t3_child_session_id({"T3CODE_THREAD_ID": launch_tid}) is None
    for recognized_host in (claude, codex, agy, buddy, pi):
        assert (
            t3.detect_t3_mode(
                recognized_host,
                env={
                    "CLAUDE_CODE_ENTRYPOINT": "t3-code",
                    "T3CODE_THREAD_ID": launch_tid,
                },
                parent_pid=40,
                read_parent=single_claude_parents.__getitem__,
                read_argv=single_claude_argv.__getitem__,
                platform="darwin",
            )
            == "main"
        )

    # T3 built-in terminal (TERM_PROGRAM=t3code, case-insensitive) always returns "none"
    # regardless of T3CODE_THREAD_ID (main or child) and across all recognized hosts.
    for term_val in ("t3code", "T3Code", "  T3CODE  "):
        for thread_val in ("thread-main-1", "thread:delegated-task:child-1"):
            for recognized_host in (claude, codex, agy, buddy, pi):
                assert (
                    t3.detect_t3_mode(
                        recognized_host,
                        env={
                            "TERM_PROGRAM": term_val,
                            "CLAUDE_CODE_ENTRYPOINT": "t3-code",
                            "T3CODE_THREAD_ID": thread_val,
                        },
                        parent_pid=40,
                        read_parent=single_claude_parents.__getitem__,
                        read_argv=single_claude_argv.__getitem__,
                        platform="darwin",
                    )
                    == "none"
                )

    # Other hosts are not recognized; Grok's processes never carry T3CODE_THREAD_ID.
    for other in ("grok", "deepseek", "zcode", None):
        assert (
            t3.detect_t3_mode(
                Host(other, "env") if other else Host(),
                env={
                    "CLAUDE_CODE_ENTRYPOINT": "t3-code",
                    "T3CODE_THREAD_ID": "thread-1",
                },
            )
            == "none"
        )

    # T3CODE_HOME resolution.
    assert t3.t3_home({"T3CODE_HOME": f" {tmp_path} "}) == tmp_path
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    assert t3.t3_home({}) == tmp_path / ".t3"
    assert t3.t3_home({"T3CODE_HOME": "   "}) == tmp_path / ".t3"

    # Process-level caching detects once per process until reset.
    calls: list[Host] = []

    def counting_detect(h: Host) -> t3.T3Mode:
        calls.append(h)
        return "main"

    t3.reset_t3_mode_cache()
    monkeypatch.setattr(t3, "detect_t3_mode", counting_detect)
    assert t3.current_t3_mode(codex) == "main"
    assert t3.current_t3_mode(claude) == "main"
    assert len(calls) == 1
    t3.reset_t3_mode_cache()
    assert t3.current_t3_mode(claude) == "main"
    assert len(calls) == 2


def test_antigravity_sessions_read_t3_acp_env_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from agentnave.host import Host
    from agentnave.native_sessions import session_file, session_model

    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.delenv("ANTIGRAVITY_APP_DATA_DIR", raising=False)
    monkeypatch.delenv("GEMINI_HOME", raising=False)

    session = "11111111-2222-4333-8444-555555555555"
    profile = tmp_path / ".t3/userdata/providers/antigravity/ac0a3dfd"
    acp = profile / "antigravity-acp"
    transcript = acp / "brain" / session / ".system_generated/logs/transcript_full.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n")

    conv_db = acp / "conversations" / f"{session}.db"
    conv_db.parent.mkdir(parents=True)
    model = b"gemini-4-neon"
    step = b"\xe2\x01" + bytes([len(model)]) + model
    with sqlite3.connect(conv_db) as db:
        db.execute("CREATE TABLE gen_metadata (idx integer, data blob)")
        db.execute("INSERT INTO gen_metadata VALUES (0, ?)", (b"\x1a" + bytes([len(step)]) + step,))
    db.close()

    # Without env vars, the isolated T3 directory is not searched.
    assert session_file(Host("antigravity"), session) is None
    assert session_model(Host("antigravity"), session) is None

    # GEMINI_HOME locates `<profile>/antigravity-acp`.
    monkeypatch.setenv("GEMINI_HOME", str(profile))
    assert session_file(Host("antigravity"), session) == transcript
    assert session_model(Host("antigravity"), session) == "gemini-4-neon"

    # ANTIGRAVITY_APP_DATA_DIR works directly even without GEMINI_HOME.
    monkeypatch.delenv("GEMINI_HOME", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_APP_DATA_DIR", str(acp))
    assert session_file(Host("antigravity"), session) == transcript
    assert session_model(Host("antigravity"), session) == "gemini-4-neon"
