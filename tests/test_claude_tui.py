from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from agentnave import claude_tui as tui
from agentnave.adapters.claude import ClaudeAdapter
from agentnave.adapters.codebuddy import CodeBuddyAdapter
from agentnave.models import InvocationRequest, InvocationStatus
from agentnave.native_prompts import prompt_from_event
from agentnave.processes import spawn_process, terminate_process_tree

pytestmark = pytest.mark.claude_tui


def _fake_terminal(
    screen: tui.Screen | None = None,
    *,
    outgoing: bytearray | None = None,
    poll: Callable[[], str] | None = None,
) -> tui.Terminal:
    buf = bytearray() if outgoing is None else outgoing
    scr = tui.Screen() if screen is None else screen

    def _cancel_unsent_paste(expected: bytes) -> bool:
        if expected and bytes(buf) == expected:
            buf.clear()
            return True
        return False

    return cast(
        tui.Terminal,
        SimpleNamespace(
            outgoing=buf,
            screen=scr,
            poll=(lambda *, write=True: poll())
            if poll is not None
            else (lambda *, write=True: scr.text()),
            flush_outgoing=lambda: None,
            has_pending_outgoing=lambda: bool(buf),
            cancel_pending_enter=lambda: buf.clear() if bytes(buf) == b"\r" else None,
            cancel_unsent_paste=_cancel_unsent_paste,
            process=SimpleNamespace(poll=lambda: None),
        ),
    )


def test_timeline_separates_transcript_rows_of_the_same_message() -> None:
    adapter = ClaudeAdapter()
    ids: set[str] = set()
    for text in ("first", "second"):
        row = tui.transcript_event(
            {
                "type": "assistant",
                "uuid": text,
                "message": {"id": "same", "content": [{"type": "text", "text": text}]},
            },
            "sid",
        )
        assert row
        [update] = adapter.timeline(row, adapter.activity(row))
        assert update.data["text"] == text
        ids.add(update.item_id)
    assert len(ids) == 2


def test_timeline_uses_all_transcript_blocks() -> None:
    from agentnave.claude_tui.turn import transcript_event

    adapter = ClaudeAdapter()
    event = transcript_event(
        {
            "type": "assistant",
            "message": {
                "id": "m",
                "content": [
                    {"type": "thinking", "thinking": "private"},
                    {"type": "text", "text": "first"},
                    {"type": "tool_use", "name": "Read", "id": "a", "input": {"path": "private"}},
                    {"type": "tool_use", "name": "Read", "id": "b"},
                    {"type": "text", "text": "second"},
                ],
            },
        },
        "s",
    )
    assert event
    updates = list(adapter.timeline(event, adapter.activity(event)))
    assert [u.kind for u in updates] == ["thinking", "assistant", "tool", "tool", "assistant"]
    assert updates[1].item_id != updates[-1].item_id
    event = transcript_event(
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "b",
                        "is_error": True,
                        "content": "private",
                    },
                    {"type": "tool_result", "tool_use_id": "a", "content": "private"},
                    {"type": "text", "text": "private"},
                ]
            },
        },
        "s",
    )
    assert event
    ends = list(adapter.timeline(event, adapter.activity(event)))
    assert [(u.item_id, u.state) for u in ends] == [("b", "failed"), ("a", "succeeded")]
    assert "private" not in repr(updates + ends)


@pytest.mark.parametrize("prefix", ["/", "!", "#", "&"])
def test_paste_sanitizes_controls_and_protects_commands(prefix: str) -> None:
    assert tui.clean_paste(" \t" + prefix + "task\r\nnext\rend\x00\x1b\x7f") == (
        "\n \t" + prefix + "task\nnext\nend"
    )
    assert tui.clean_paste("中文\ttext\nline") == "中文\ttext\nline"


def test_paste_normalizes_newlines_filters_controls_and_bidi() -> None:
    # U+2028/U+2029 and C1 controls never reach Claude Code; bidi controls are refused.
    assert tui.clean_paste("a\u2028b\u2029c\x85d\x9be") == "a\nb\ncde"
    assert tui.clean_paste("left\u202eright") == "leftright"


def test_paste_protects_zero_width_commands_and_exit_words_while_keeping_prose_zwj() -> None:
    # Leading zero-width format characters must not bypass newline protection for any command
    # prefix or exit word, and body ZWJ emoji joiners must stay intact even after a leading path.
    for prefix in ("/", "!", "#", "&"):
        assert tui.clean_paste(f"\u200b{prefix}cmd") == f"\n\u200b{prefix}cmd"
    assert tui.clean_paste("exit") == "\nexit"
    assert tui.clean_paste("e\u200bxit") == "\ne\u200bxit"
    assert tui.clean_paste("  QUIT ") == "\n  QUIT "
    assert tui.clean_paste("/path/to/file\nhello 👨‍👩‍👧‍👦") == "\n/path/to/file\nhello 👨‍👩‍👧‍👦"
    # Prose keeps its format characters, such as an emoji's zero-width joiner.
    assert tui.clean_paste("a\u200db") == "a\u200db"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("\x1b[32m❯\x1b[0m", "ready"),
        ("❯ Do you trust this folder?", "trust"),
        ("❯ Resume this conversation?", "cold_resume"),
        ("❯ Resume from summary", "summary"),
        ("Resume full session as-is", "summary"),
        ("Resuming from a summary uses less.", "summary"),
        ("❯ Select login method", "login"),
        ("Choose the text style\n❯ ✔ Dark mode", "onboarding_enter"),
        ("Security notes:\nPress Enter to continue…", "onboarding_enter"),
        ("Use Claude Code's terminal setup?\n❯ 1. Yes", "onboarding_skip"),
        ("Bypass Permissions mode\n❯ No, exit\n  Yes, I accept", "mode_consent"),
        ("Do you want to use this API key?\n  Yes\n❯ No (recommended)", "api_key"),
        ("❯ Some new menu\nEnter to confirm · Esc to cancel", "unknown"),
        ("❯ Do you want to proceed?", "permission"),
        ("Ready to code?\n Would you like to proceed?\n ❯ 1. Yes", "permission"),
        ('MCP server "x" requests your input\n  ❯ * Name:', "permission"),
        ("Unrecognized welcome screen", "unknown"),
        # The conversation above the input box or a dialog can quote any dialog's words.
        (
            "❯ say it\n⏺ Run /login. Do you trust this folder?\n────────────────────────────────────────\n❯\n────────────────────────────────────────\n  ? for shortcuts",
            "ready",
        ),
        (
            "⏺ Run /login.\n────────────────────────────────────────\n Bash command\n Do you want to proceed?\n ❯ 1. Yes\n   3. No",
            "permission",
        ),
    ],
)
def test_screen_dialogs_take_precedence_over_prompt(text: str, kind: str) -> None:
    assert tui.classify_screen(text) == kind


def test_open_menu_is_told_apart_from_task_text_that_quotes_one() -> None:
    menu = "⏺ Run /login.\n────────────────────────────────────────\n Do you want to proceed?\n ❯ 1. Yes\n   3. No\n\n Esc to cancel"
    assert tui.dialog_open(menu)
    pasted = "────────────────────────────────────────\n❯ Explain: Do you want to proceed? ❯ 1. Yes · Esc to cancel\n────────────────────────────────────────\n  ? for shortcuts"
    assert not tui.dialog_open(pasted)


@pytest.mark.parametrize(
    ("extra", "consent"),
    [
        (["--permission-mode", "bypassPermissions"], {"skipDangerousModePermissionPrompt": True}),
        (["--model", "haiku", "--permission-mode", "auto"], {"skipAutoPermissionPrompt": True}),
        (["--permission-mode", "default"], {}),
        (["--permission-mode"], {}),
    ],
)
def test_settings_carry_print_parity_and_the_tier_consent_only(
    extra: list[str], consent: dict[str, object], tmp_path: Path
) -> None:
    settings = json.loads(tui.write_settings(tmp_path, extra).read_text())
    assert {k: v for k, v in settings.items() if k != "hooks"} == {**tui.PRINT_PARITY, **consent}


def test_menu_selection_matches_the_whole_choice() -> None:
    assert tui.selected("  No, exit\n❯ Yes, I trust this folder", "yes, i trust this folder")
    assert not tui.selected("❯ No, exit\n  Yes, I trust this folder", "yes, i trust this folder")
    assert tui.selected("❯ Yes\n  No (recommended)", "yes")
    assert not tui.selected("  Yes\n❯ No (recommended)", "yes")


def _repository_prompt(path: Path, choices: str) -> str:
    return (
        f"Trust this repository?\n{path}\nFiles here can run code without asking.\n"
        "Learn more: https://code.claude.com/docs/en/permissions\n"
        f"{choices}\nenter to confirm · esc to cancel"
    )


@pytest.mark.parametrize("yes_first", [False, True])
def test_startup_repository_trust_waits_for_selected_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, yes_first: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    terminal = _fake_terminal()
    turn = tui.Turn("sid")
    yes = "Yes, I trust this repository"
    choices = f"  {yes}\n❯ No, exit" if yes_first else f"❯ No, exit\n  {yes}"
    screen = _repository_prompt(tmp_path, choices)
    assert tui.classify_screen(screen) == "trust"
    startup = tui.Startup(terminal, turn, previous=screen, stable_since=0)
    assert startup.step(screen) is None
    assert bytes(terminal.outgoing) == (b"\x1b[A" if yes_first else b"\x1b[B")
    assert not turn.warnings
    terminal.outgoing.clear()
    chosen = screen.replace("❯ No", "  No").replace("  Yes", "❯ Yes")
    assert startup.step(chosen) is None
    assert not terminal.outgoing
    startup.stable_since = 0
    assert startup.step(chosen) is None
    assert bytes(terminal.outgoing) == b"\r"
    assert any("its repository trust prompt" in warning for warning in turn.warnings)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("{cwd}", "{other}"),
        ("{cwd}", "{other}\n{cwd}"),
        ("Trust this repository?", "Do you trust this folder?"),
        ("Yes, I trust this repository", "Yes, I trust this repository and all others"),
        ("No, exit", "否，退出"),
        ("  Yes", "❯ Yes"),
    ],
)
def test_startup_repository_trust_rejects_unverified_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    monkeypatch.chdir(tmp_path)
    terminal = _fake_terminal()
    screen = _repository_prompt(tmp_path, "❯ No, exit\n  Yes, I trust this repository")
    screen = screen.replace(
        old.format(cwd=tmp_path), new.format(other=tmp_path.parent, cwd=tmp_path)
    )
    startup = tui.Startup(terminal, tui.Turn("sid"), previous=screen, stable_since=0)
    assert startup.step(screen) is False
    assert not terminal.outgoing


def test_repository_question_in_permission_preview_keeps_dialog_open() -> None:
    screen = "Trust this repository?\nDo you want to run this command?\n❯ 1. Yes\n2. No"
    assert tui.classify_screen(screen) == "permission"
    assert tui.dialog_open(screen)


def test_repository_trust_ignores_ansi_when_checking_path_position(tmp_path: Path) -> None:
    question = "\x1b[1mTrust this repository?\x1b[0m"
    path = f"\x1b[32m{tmp_path}\x1b[0m"
    assert tui.workspace_matches(f"{question}\n{path}", str(tmp_path))
    assert not tui.workspace_matches(f"{question}\nOther text\n{path}", str(tmp_path))


def test_startup_trust_checks_displayed_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    alias = tmp_path.parent / (tmp_path.name + "-alias")
    alias.symlink_to(tmp_path)
    terminal = _fake_terminal()
    turn = tui.Turn("sid")
    screen = (
        f"Accessing workspace:\n{alias}\n❯ No, exit\n  Yes, I trust this folder\nEnter to confirm"
    )
    startup = tui.Startup(terminal, turn, previous=screen, stable_since=0)
    assert startup.step(screen) is None
    assert bytes(terminal.outgoing) == b"\x1b[B"
    terminal.outgoing.clear()
    bad = screen.replace(str(alias), str(tmp_path.parent))
    startup.previous, startup.stable_since = bad, 0
    assert startup.step(bad) is False
    assert "does not match cwd" in str(turn.error)
    assert not terminal.outgoing


def test_startup_trusts_a_worktree_only_with_its_own_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    main, other = tmp_path / "main", tmp_path / "other"
    for repo in (main, other):
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "init",
            ],
            check=True,
        )
    linked = tmp_path / "linked"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(linked)], check=True)
    monkeypatch.chdir(linked)

    def dialog(repository: Path) -> str:
        return (
            f"Accessing workspace:\n{linked}\nQuick safety check\n"
            f"This folder is part of the repository at:\n{repository}\n"
            "Saying yes trusts that whole repository.\n"
            "❯ No, exit\n  Yes, I trust this folder and its repository\nEnter to confirm"
        )

    terminal = _fake_terminal()
    turn = tui.Turn("sid")
    screen = dialog(main)
    startup = tui.Startup(terminal, turn, previous=screen, stable_since=0)
    assert startup.step(screen) is None
    assert bytes(terminal.outgoing) == b"\x1b[B"
    terminal.outgoing.clear()
    chosen = screen.replace("❯ No, exit\n  Yes", "  No, exit\n❯ Yes")
    startup.previous, startup.stable_since = chosen, 0
    assert startup.step(chosen) is None
    assert bytes(terminal.outgoing) == b"\r"
    assert any("folder and repository trust prompt" in w for w in turn.warnings)
    # Another repository's root is never trusted for this folder.
    terminal.outgoing.clear()
    bad = dialog(other)
    startup = tui.Startup(terminal, turn, previous=bad, stable_since=0)
    assert startup.step(bad) is False
    assert "does not match cwd" in str(turn.error)
    assert not terminal.outgoing


def test_login_screen_blocks_as_unauthenticated_and_cools_the_account() -> None:
    from agentnave import provider_health

    terminal = _fake_terminal()
    turn = tui.Turn("sid")
    screen = "Select login method:\n❯ 1. Claude account with subscription\n  2. Anthropic Console"
    startup = tui.Startup(terminal, turn, previous=screen, stable_since=0)
    assert startup.step(screen) is False
    parsed = ClaudeAdapter().parse(1, json.dumps(turn.result()).encode(), b"")
    assert parsed.status is InvocationStatus.BLOCKED
    # Not the permission wording, which would keep an unlogged account from cooling down.
    assert "permission required" not in str(parsed.error_message)
    assert (
        provider_health.classify(
            parsed.status, "provider_error", parsed.error_message, ["provider_failed"]
        )
        == "auth"
    )


def test_blocked_keeps_screen_out_of_error_and_provider_health() -> None:
    from agentnave import provider_health

    turn = tui.Turn("sid")
    screen = "─" * 40 + "\nusage limit reached\nAPI Usage Billing\n" + "─" * 40
    tui.blocked(turn, "unexpected startup permission dialog", screen)
    assert turn.error == (
        "permission required: Claude interactive runtime blocked: "
        "unexpected startup permission dialog"
    )
    assert "usage limit" not in str(turn.error) and "Billing" not in str(turn.error)
    excerpt = next(w for w in turn.warnings if w.startswith("Claude interactive runtime screen:"))
    # Box characters are flattened away, so words in the excerpt are not split by borders.
    assert "usage limit reached" in excerpt and "─" not in excerpt
    tui.blocked(turn, "another reason", screen)
    assert (
        len([w for w in turn.warnings if w.startswith("Claude interactive runtime screen:")]) == 1
    )
    parsed = ClaudeAdapter().parse(1, json.dumps(turn.result()).encode(), b"")
    assert parsed.status is InvocationStatus.BLOCKED
    assert (
        provider_health.classify(
            parsed.status,
            "provider_error",
            parsed.error_message,
            ["provider_failed"],
        )
        is None
    )


def test_fatal_startup_screen_waits_for_end_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = 1.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    screen = "Select login method:\n❯ 1. Claude account with subscription"
    terminal = _fake_terminal()
    turn = tui.Turn("sid")
    startup = tui.Startup(terminal, turn, previous=screen, stable_since=1.0)
    clock = 1.5  # Past SETTLE but not END_SETTLE: a redraw may still be painting the resume text.
    assert startup.step(screen) is None
    assert turn.error is None and not terminal.outgoing
    clock = 2.05
    assert startup.step(screen) is False
    assert "not logged in" in str(turn.error)


def test_summary_resume_retries_esc_then_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = 5.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    screen = "Resume from summary\nResuming from a summary uses less."
    terminal = _fake_terminal()
    turn = tui.Turn("sid")
    startup = tui.Startup(terminal, turn, previous=screen, stable_since=0.0)
    for _ in range(tui.STARTUP_TRIES):
        assert startup.step(screen) is None
        assert bytes(terminal.outgoing) == b"\x1b"  # Esc resumes the full session as-is.
        terminal.outgoing.clear()
        clock += 0.5
    assert startup.step(screen) is False
    assert "summary screen stayed after answering it" in str(turn.error)
    assert any("Esc to resume the full session as-is" in w for w in turn.warnings)


@pytest.mark.parametrize(
    "screen",
    [
        # Quoted in the input box: no dialog is open, Enter would submit the text.
        "─" * 40 + "\n❯ Explain the quoted dialog:\nAllow external CLAUDE.md file imports?\n"
        "❯ Yes, allow external imports\n  No, disable external imports\n"
        + "─" * 40
        + "\n? for shortcuts",
        # A permission dialog quoting the import dialog in its command preview.
        "─" * 40 + "\n Bash command\n   cat <<'EOF'\n   Allow external CLAUDE.md file imports?\n"
        "   ❯ Yes, allow external imports\n   EOF\n Do you want to proceed?\n ❯ 1. Yes\n"
        "   3. No\n Enter to confirm · Esc to cancel",
        # An old quote's cursor above the dialog is not the dialog's cursor.
        "❯ Yes, allow external imports\n" + "─" * 40 + "\nAllow external CLAUDE.md file imports?\n"
        "  No, disable external imports\n  Yes, allow external imports\nEnter to confirm",
    ],
)
def test_startup_confirmation_reads_only_the_open_dialog(screen: str) -> None:
    terminal = _fake_terminal()
    startup = tui.Startup(terminal, tui.Turn("sid"), previous=screen, stable_since=0)
    assert startup.step(screen) is False
    assert not terminal.outgoing


def test_startup_holds_the_first_paste_while_a_menu_cursor_looks_like_the_prompt() -> None:
    menu = "─" * 40 + "\n Select an account\n ❯ Personal\n   Work\n\n Esc to cancel"
    assert tui.classify_screen(menu) == "ready" and tui.dialog_open(menu)
    terminal = _fake_terminal()
    turn = tui.Turn("sid")
    startup = tui.Startup(terminal, turn, previous=menu, stable_since=0)
    assert startup.step(menu) is None
    assert not terminal.outgoing and turn.error is None
    prompt = "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  ? for shortcuts"
    startup.previous, startup.stable_since = prompt, 0
    assert startup.step(prompt) is True


def test_ready_waits_for_complete_quiet_input(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = 1.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    screen = tui.Screen()
    terminal = _fake_terminal(screen)
    startup = tui.Startup(terminal, tui.Turn("sid"))
    rule = "─" * 40
    screen.feed(f"{rule}\r\n❯ ".encode())
    assert startup.step(screen.text()) is None
    clock = 1.4
    assert startup.step(screen.text()) is None  # Still missing the lower border.
    screen.feed(f"\r\n{rule}\r\nEsc to cancel".encode())
    assert startup.step(screen.text()) is None
    clock = 1.8
    assert startup.step(screen.text()) is None  # A menu footer wins even below a border.
    screen.feed(b"\r\x1b[2K")
    assert startup.step(screen.text()) is None
    clock = 2.1
    screen.feed(b"\x1b[0m")  # Same visible frame still counts as a redraw.
    assert startup.step(screen.text()) is None
    clock = 2.4
    screen.feed(b"\x1b[")
    assert startup.step(screen.text()) is None
    clock = 2.8
    assert startup.step(screen.text()) is None  # Split terminal escape.
    screen.feed(b"0m")
    assert startup.step(screen.text()) is None
    clock = 3.14
    assert startup.step(screen.text()) is None
    clock = 3.16
    assert startup.step(screen.text()) is True


_STARTUP_RULE = "─" * 200
_STARTUP_NOTICE = (
    f"See https://code.claude.com/docs/en/changelog for details\n{_STARTUP_RULE}\n"
    "Autocompact now defaults to 400k tokens\n"
    "Auto will now compact near 400k tokens instead of 1M.\n"
    "Quality should stay the same for most tasks at this limit."
)
_STARTUP_PROMPT = f"{_STARTUP_RULE}\n❯ Try asking Claude"
_STARTUP_INPUT = f"{_STARTUP_PROMPT}\n{_STARTUP_RULE}\n? for shortcuts"
_SNOW_FRAME = ("❄\n" + _STARTUP_INPUT).replace("\n", "\r\n").encode()


def test_ready_settles_while_snow_redraws_above_input(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = 0.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    screen = tui.Screen()
    terminal = _fake_terminal(screen)
    startup = tui.Startup(terminal, tui.Turn("sid"))
    screen.feed(_SNOW_FRAME)
    assert startup.step(screen.text()) is None
    for flake in ("*", "❄"):
        clock += 0.12
        screen.feed(f"\x1b[H{flake}".encode())
        assert startup.step(screen.text()) is None
    clock = 0.36
    screen.feed(b"\x1b[H*")
    assert startup.step(screen.text()) is True
    assert not terminal.outgoing


@pytest.mark.parametrize(
    "interrupt",
    [
        pytest.param("\x1b[", id="split-escape"),
        pytest.param("\x1b[5;1H\x1b[KEsc to cancel", id="menu-footer"),
        pytest.param("\x1b[5;1HDo you want to proceed?", id="permission"),
        pytest.param("\x1b[3;3HNew suggestion", id="prompt-change"),
        pytest.param("\x1b[2;200H\x1b[K", id="upper-border-change"),
        pytest.param("", id="outgoing"),
    ],
)
def test_ready_restarts_settle_after_interrupted_snow(
    monkeypatch: pytest.MonkeyPatch, interrupt: str
) -> None:
    clock = 0.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    screen = tui.Screen()
    terminal = _fake_terminal(screen)
    startup = tui.Startup(terminal, tui.Turn("sid"))
    screen.feed(_SNOW_FRAME)
    assert startup.step(screen.text()) is None
    clock = 0.36
    if not interrupt:
        terminal.outgoing.extend(b"\r")
    screen.feed(f"\x1b[H*{interrupt}".encode())
    assert startup.step(screen.text()) is None
    clock = 0.48
    terminal.outgoing.clear()
    if screen.incomplete():
        screen.feed(b"0m")
    screen.feed(b"\x1b[2J\x1b[H" + _SNOW_FRAME)
    assert startup.step(screen.text()) is None
    clock += tui.READY_SETTLE - 0.01
    assert startup.step(screen.text()) is None
    clock += 0.02
    assert startup.step(screen.text()) is True


def _replay_startup(
    monkeypatch: pytest.MonkeyPatch, text: str, *, redraw: bool = False
) -> tuple[bool, tui.Turn]:
    now = 0.0
    screen = tui.Screen()
    screen.feed(text.replace("\n", "\r\n").encode())

    def poll() -> str:
        nonlocal now
        now += 0.05
        if redraw:
            screen.feed(b"\x1b[0m")  # Text-identical terminal update.
        return screen.text()

    terminal = _fake_terminal(screen, poll=poll)
    monkeypatch.setattr(tui.time, "monotonic", lambda: now)
    turn = tui.Turn("sid")
    ready = tui.await_ready(terminal, turn)
    assert not terminal.outgoing
    return ready, turn


@pytest.mark.parametrize(
    ("text", "expected_error"),
    [
        pytest.param(f"{_STARTUP_NOTICE}\n{_STARTUP_INPUT}", None, id="notice-above-input"),
        pytest.param(f"{_STARTUP_INPUT}\n{_STARTUP_NOTICE}", None, id="notice-below-input"),
        pytest.param(
            f"{_STARTUP_INPUT}\n{_STARTUP_NOTICE}\nPress Enter to continue",
            "startup timed out",
            id="confirm-footer",
        ),
        pytest.param(
            f"{_STARTUP_INPUT}\n{_STARTUP_NOTICE}\n{_STARTUP_RULE}\n"
            "Do you want to proceed?\n❯ 1. Yes\n  2. No\nEnter to confirm",
            "unexpected startup permission dialog",
            id="permission-menu",
        ),
        pytest.param(_STARTUP_NOTICE, "startup timed out", id="no-input"),
    ],
)
def test_startup_notice_requires_a_ready_input(
    monkeypatch: pytest.MonkeyPatch, text: str, expected_error: str | None
) -> None:
    ready, turn = _replay_startup(monkeypatch, text)
    assert ready is (expected_error is None)
    if expected_error is None:
        assert turn.error is None
    else:
        result = ClaudeAdapter().parse(1, json.dumps(turn.result()).encode(), b"")
        assert result.status is InvocationStatus.BLOCKED
        assert result.error_message and expected_error in result.error_message


@pytest.mark.parametrize("redraw", [False, True], ids=["missing-border", "redraw"])
def test_startup_timeout_diagnostics_survive_adapter_truncation(
    monkeypatch: pytest.MonkeyPatch, redraw: bool
) -> None:
    prompt = _STARTUP_INPUT if redraw else _STARTUP_PROMPT
    ready, turn = _replay_startup(monkeypatch, f"{_STARTUP_NOTICE}\n{prompt}", redraw=redraw)
    assert not ready
    result = ClaudeAdapter().parse(1, json.dumps(turn.result()).encode(), b"")
    assert result.status is InvocationStatus.BLOCKED
    # The screen excerpt rides in warnings, not in the error provider_health classifies.
    assert result.error_message and ". Screen: " not in result.error_message
    assert result.error_message and len(result.error_message) < 512
    diagnosis = result.error_message
    assert "startup timed out without becoming ready" in diagnosis
    fields = f"(kind=ready, input_ready={redraw}, menu=False, frame_complete=True, quiet_ms="
    assert fields in diagnosis
    quiet_ms = int(diagnosis.split("quiet_ms=", 1)[1].split(")", 1)[0])
    assert quiet_ms >= 0
    assert (quiet_ms < tui.READY_SETTLE * 1000) is redraw
    assert any(w.startswith("Claude interactive runtime screen:") for w in result.warnings)


@pytest.mark.parametrize(
    ("prompt", "echo", "submit_at", "retry"),
    [
        ("hello world", "hello world", 0.55, False),
        ("a" * 300, "a" * 198 + "\n" + "a" * 102, 0.55, False),
        ("hello\nworld", "[Pasted text: 2 lines]", 0.8, False),
        ("界" * 32768, "[Pasted text #1 +1 lines]", 1.7, False),
        ("hello world", "[Pasted text #1 +0 lines]", 0.8, True),
    ],
    ids=["short", "wrapped", "multiline", "large-utf8", "badge-retry"],
)
def test_delivery_uses_live_echo_size_and_transcript_ack(
    prompt: str,
    echo: str,
    submit_at: float,
    retry: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tick = 0
    sent: list[float] = []
    outgoing = bytearray()
    turn = tui.Turn("sid")
    rule = "─" * 40
    menu = f"{rule}\nDo you want to proceed?\n❯ 1. Yes\nEsc to cancel"
    transcript = tui.Transcript("sid")
    placeholder = f'Try "{echo.splitlines()[0][:80]}"'
    start_screen = tui.Screen()
    start_screen.feed(f"{rule}\r\n❯ {placeholder}\r\n{rule}".encode())
    monkeypatch.setattr(tui.time, "monotonic", lambda: tick / 100)

    def ignore_answers(_answers: tui.Answers, _directory: Path, _turn: tui.Turn) -> None:
        pass

    monkeypatch.setattr(tui.Answers, "poll", ignore_answers)

    def poll() -> str:
        nonlocal tick
        tick += 5
        if tick >= 20 and outgoing.startswith(b"\x1b[200~"):
            assert outgoing == b"\x1b[200~" + prompt.encode() + b"\x1b[201~"
            outgoing.clear()
        if bytes(outgoing) == b"\r":
            sent.append((tick - 5) / 100)  # The previous poll queued Enter.
            outgoing.clear()
        if sent:
            if not retry or len(sent) == 2:
                if tick >= round(sent[-1] * 100) + 350:
                    turn.hook({"hook_event_name": "Stop", "background_tasks": []})
                    return ""
            elif round(sent[0] * 100) + 280 <= tick < round(sent[0] * 100) + 340:
                return menu  # The delivery retry becomes due while a menu is open.
        # Old text, a stale badge and the placeholder must not count. Only at 400 ms does
        # the live prompt show the complete replacement.
        content = echo if tick >= 40 else echo[:4] if tick >= 25 else placeholder
        return f"❯ {echo}\n[Pasted text: 2 lines]\n{rule}\n❯ {content}\n{rule}"

    user_row: dict[str, object] = {"type": "user", "message": {"content": prompt}}
    reply_rows: list[dict[str, object]] = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}},
        {"type": "system", "subtype": "turn_duration"},
    ]
    acknowledged = False

    def read() -> list[dict[str, object]]:
        nonlocal acknowledged
        if len(sent) != (2 if retry else 1):
            return []
        if tick >= round(sent[-1] * 100) + 350:
            return reply_rows
        if not acknowledged:
            acknowledged = True
            return [user_row]
        return []

    monkeypatch.setattr(transcript, "read", read)
    terminal = _fake_terminal(start_screen, outgoing=outgoing, poll=poll)
    tui.await_turn(terminal, turn, transcript, tmp_path, prompt)
    assert turn.done and turn.user_seen and turn.error is None
    assert sent == ([submit_at, submit_at + 3.4] if retry else [submit_at])


def test_screen_erases_dismissed_dialog_and_handles_split_cursor_query() -> None:
    screen = tui.Screen()
    screen.feed("Resume this conversation?\r\n❯ 1. Resume".encode())
    assert tui.classify_screen(screen.text()) == "cold_resume"
    screen.feed(b"\x1b[1A\r\x1b[2K\x1b[1B\r\x1b[2K")
    screen.feed("❯".encode())
    assert tui.classify_screen(screen.text()) == "ready"
    assert screen.feed(b"\x1b[") == 0
    assert screen.feed(b"6n") == 1


def test_screen_skips_short_escapes_claude_emits_at_startup() -> None:
    screen = tui.Screen()
    screen.feed(b"\x1b7\x1b[r\x1b8\x1b=\x1b(B\x1bP>|xterm\x1b\\\x1b[?2004h")
    screen.feed("❯ ready".encode())
    assert screen.text() == "❯ ready"


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY runtime")
@pytest.mark.parametrize(
    "exc",
    [subprocess.TimeoutExpired("ps", 5), OSError("ps unavailable")],
    ids=["timeout", "oserror"],
)
def test_spawned_groups_returns_empty_when_ps_fails(
    exc: BaseException, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise exc

    monkeypatch.setattr("agentnave.claude_tui.terminal.subprocess.run", fail)
    assert tui.spawned_groups(os.getpid()) == set()


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY runtime")
def test_finished_terminal_hangs_up_and_reaps_claude() -> None:
    assert sys.platform != "win32"
    code = """
import os, signal, sys, time
def on_term(*_):
    try:
        assert os.read(0, 1) == b""
    except OSError:
        pass  # The hung-up slave can also return EIO.
    sys.exit(23)
signal.signal(signal.SIGTERM, on_term)
print("READY", flush=True)
time.sleep(60)
"""
    terminal = tui.Terminal(sys.executable, ["-c", code])
    try:
        deadline = time.monotonic() + 5
        while "READY" not in terminal.poll() and time.monotonic() < deadline:
            pass
        assert "READY" in terminal.screen.text()
    finally:
        terminal.close(turn_finished=True)
    assert terminal.process.returncode == 23
    with pytest.raises(ChildProcessError):
        os.waitpid(terminal.process.pid, os.WNOHANG)
    with pytest.raises(OSError):
        os.fstat(terminal.master)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
@pytest.mark.parametrize("turn_finished", [True, False], ids=["finished", "cancel"])
def test_terminal_kills_term_ignoring_claude_and_its_tool_group(
    turn_finished: bool, tmp_path: Path
) -> None:
    assert sys.platform != "win32"
    term_seen = tmp_path / "child-term"
    tool = f"""
import os, signal, time
from pathlib import Path
signal.signal(signal.SIGTERM, lambda *_: Path({str(term_seen)!r}).touch())
print(os.getpid(), flush=True)
time.sleep(60)
"""
    code = f"""
import signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
subprocess.Popen([sys.executable, "-c", {tool!r}], process_group=0)
time.sleep(60)
"""
    terminal = tui.Terminal(sys.executable, ["-c", code])
    try:
        deadline = time.monotonic() + 5
        pid_text = ""
        while not pid_text.isdigit() and time.monotonic() < deadline:
            pid_text = terminal.poll()
        pid = int(pid_text)
        assert os.getpgid(pid) == pid
    finally:
        started = time.monotonic()
        terminal.close(turn_finished=turn_finished)
    assert time.monotonic() - started < (0.9 if turn_finished else 1.9)
    assert term_seen.exists()
    assert terminal.process.returncode == -signal.SIGKILL
    with pytest.raises(ChildProcessError):
        os.waitpid(terminal.process.pid, os.WNOHANG)
    assert_tool_reaped(pid)


def assert_tool_reaped(pid: int) -> None:
    deadline = time.monotonic() + 2
    while True:
        status = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True, check=False
        ).stdout.strip()
        # The helper reaps its direct child. The OS reaps reparented grandchildren.
        if not status or (sys.platform != "darwin" and status.startswith("Z")):
            break
        assert time.monotonic() < deadline, (pid, status)
        time.sleep(0.01)


@pytest.mark.skipif(os.name == "nt", reason="POSIX supervisor")
@pytest.mark.asyncio
async def test_supervisor_cancel_cleans_tool_group_after_its_parent_has_exited(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "tool.pid"
    tool = f"""
import os, signal, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path({str(pid_file)!r}).write_text(str(os.getpid()))
time.sleep(60)
"""
    claude = f"""
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", {tool!r}], process_group=0)
time.sleep(60)
"""
    helper = f"""
import signal, sys, time
from agentnave import claude_tui as tui
signal.signal(signal.SIGTERM, tui.terminate)
terminal = tui.Terminal(sys.executable, ["-c", {claude!r}])
try:
    time.sleep(60)
finally:
    try:
        terminal.process.wait(timeout=0.5)
        assert not terminal.groups  # No poll discovered the group while Claude was alive.
    finally:
        terminal.close()
"""
    supervised = await spawn_process((sys.executable, "-c", helper), tmp_path)
    process = supervised.process
    try:
        deadline = time.monotonic() + 5
        while not pid_file.exists() or not pid_file.read_text():
            assert time.monotonic() < deadline
            await asyncio.sleep(0.01)
        pid = int(pid_file.read_text())
        await terminate_process_tree(process, completion=supervised.completion)
        assert_tool_reaped(pid)
        assert (await supervised.completion).returncode == 128 + signal.SIGTERM
    finally:
        if process.returncode is None:
            await terminate_process_tree(process, completion=supervised.completion)


def test_transcript_projection_skips_metadata_and_sidechains() -> None:
    message = {
        "role": "assistant",
        "model": "main-model",
        "content": [{"type": "text", "text": "ok"}],
    }
    row: dict[str, object] = {"type": "assistant", "message": message}
    event = tui.transcript_event(row, "sid")
    assert event is not None
    assert event == {
        "type": "assistant",
        "message": message,
        "session_id": "sid",
        "parent_tool_use_id": None,
    }
    assert ClaudeAdapter().event_model(event) == "main-model"
    assert ClaudeAdapter().activity(event) is not None
    for extra in ({"isSidechain": True}, {"isMeta": True}, {"type": "progress"}):
        assert tui.transcript_event(row | extra, "sid") is None


def test_result_keeps_last_answer_denials_stop_failure_and_warnings() -> None:
    turn = tui.Turn(
        "sid",
        assistant={"content": [{"type": "text", "text": "partial"}], "stop_reason": "end_turn"},
    )
    turn.hook({"hook_event_name": "PermissionRequest", "tool_name": "Bash"})
    turn.hook({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"})
    turn.hook({"hook_event_name": "PermissionDenied", "tool_name": "Edit"})
    warning = tui.cold_resume_warning(
        "Resume this conversation?\nThis conversation has been inactive for 3d 19h 47m "
        "and is 293.4k tokens long. Resuming it will use about 5% of your 5-hour usage limit."
    )
    turn.warnings.append(warning)
    payload = turn.result()
    assert payload["stop_reason"] == "end_turn"
    parsed = ClaudeAdapter().parse(0, json.dumps(payload).encode(), b"")
    assert parsed.output == "partial" and parsed.status is InvocationStatus.SUCCEEDED
    assert "3d 19h 47m" in parsed.warnings[0]
    assert "293.4k" in parsed.warnings[0] and "5%" in parsed.warnings[0]
    assert "denied 1 tool call(s)" in parsed.warnings[1]
    turn.hook({"hook_event_name": "StopFailure", "error": "authentication_failed"})
    # Check StopFailure independently of permission denials (which also block failures).
    turn.denials.clear()
    parsed = ClaudeAdapter().parse(1, json.dumps(turn.result()).encode(), b"")
    assert parsed.status is InvocationStatus.BLOCKED
    assert parsed.output == "partial" and parsed.warnings == (warning,)
    assert "authentication_failed" in str(parsed.error_message)
    turn.hook({"hook_event_name": "StopFailure", "error": "rate_limit"})
    assert (
        ClaudeAdapter().parse(1, json.dumps(turn.result()).encode(), b"").status
        is InvocationStatus.FAILED
    )


def test_adapter_always_runs_the_interactive_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = ClaudeAdapter()
    monkeypatch.setattr(adapter, "executable_path", lambda: "/fake/claude")
    request = InvocationRequest(
        "claude", "work", tmp_path, session_id="sid", provider_options={"model": "sonnet"}
    )
    # Scope the os.name patch so pathlib never constructs WindowsPath on POSIX.
    with monkeypatch.context() as platform:
        platform.setattr("agentnave.adapters.claude.os.name", "posix")
        command = adapter.prepare(request)
    assert command.argv[:4] == (sys.executable, "-I", "-m", "agentnave.claude_tui")
    assert command.argv[4:] == (
        "run",
        "--claude",
        "/fake/claude",
        "--resume",
        "sid",
        "--",
        "--model",
        "sonnet",
    )
    assert command.stdin == b'{"prompt": "work"}\n' and command.capture_line is not None
    assert command.keep_stdin_open
    assert adapter.can_answer_questions(request)
    with monkeypatch.context() as platform:
        platform.setattr("agentnave.adapters.claude.os.name", "nt")
        assert adapter.prepare(request).argv[4] == "run"
    assert adapter.option_args(request) == ("--model", "sonnet")
    # The retired switch is an unknown option now (ADR-0056).
    for value in (True, False):
        with pytest.raises(ValueError, match="unsupported claude options: interactive"):
            adapter.prepare(
                InvocationRequest("claude", "w", tmp_path, provider_options={"interactive": value})
            )
    # The permission tier's fallback mode reaches the interactive run.
    tier = {"permission_mode": "auto", "permission_fallback": "bypassPermissions"}
    with monkeypatch.context() as platform:
        platform.setattr("agentnave.adapters.claude.os.name", "posix")
        fallback = adapter.prepare(
            InvocationRequest("claude", "w", tmp_path, provider_options=tier)
        )
    assert fallback.argv[4:] == (
        "run",
        "--claude",
        "/fake/claude",
        "--fallback",
        "bypassPermissions",
        "--",
        "--permission-mode",
        "auto",
    )
    for wrong in ({"permission_fallback": "auto"}, {**tier, "permission_fallback": "default"}):
        with pytest.raises(ValueError, match="permission_fallback"):
            adapter.prepare(InvocationRequest("claude", "w", tmp_path, provider_options=wrong))
    with pytest.raises(ValueError, match="unsupported"):
        CodeBuddyAdapter().prepare(
            InvocationRequest("codebuddy", "w", tmp_path, provider_options=tier)
        )


def test_child_environment_only_changes_the_interactive_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in tui.STRIP_ENV:
        monkeypatch.setenv(name, "host-value")
    monkeypatch.setenv("HERDR_PANE_ID", "pane-1")
    monkeypatch.setenv("HERDR_SOCKET", "/tmp/herdr.sock")
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread-1")
    monkeypatch.setenv("T3CODE_HOME", "/tmp/t3")
    monkeypatch.setenv("PATH", os.pathsep.join([os.path.dirname(sys.executable), "/usr/bin"]))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/custom/config")
    monkeypatch.delenv("AGENTNAVE_DISPATCHED", raising=False)
    env = tui.child_environment("/provider/bin/claude")
    assert not set(tui.STRIP_ENV).intersection(env)
    assert "HERDR_PANE_ID" not in env and "HERDR_SOCKET" not in env
    assert "T3CODE_THREAD_ID" not in env and "T3CODE_HOME" not in env
    assert env["PATH"].split(os.pathsep) == ["/provider/bin", "/usr/bin"]
    assert env["CLAUDE_CONFIG_DIR"] == "/custom/config" and env["TERM"] == "xterm-256color"
    expected_dispatched = "1" if os.name == "nt" else str(os.getsid(0))
    assert env["AGENTNAVE_DISPATCHED"] == expected_dispatched
    assert "AGENTNAVE_DISPATCHED" not in os.environ
    monkeypatch.setenv("AGENTNAVE_DISPATCHED", "supervisor-marker")
    assert tui.child_environment("/provider/bin/claude")["AGENTNAVE_DISPATCHED"] == (
        "supervisor-marker"
    )
    assert os.environ["CLAUDE_CODE_CHILD_SESSION"] == "host-value"
    assert os.environ["HERDR_PANE_ID"] == "pane-1"
    assert os.environ["T3CODE_HOME"] == "/tmp/t3"


def test_every_path_strips_the_same_host_session_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.adapters.claude import HOST_SESSION_ENV

    # The interactive child and the usage query both drop them.
    assert set(HOST_SESSION_ENV) <= set(tui.STRIP_ENV)
    assert {
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
        "CLAUDE_CODE_ACCOUNT_UUID",
    } <= set(HOST_SESSION_ENV)

    # An absolute path, as when the CLI is installed.
    def installed(_self: ClaudeAdapter) -> str:
        return sys.executable

    monkeypatch.setattr(ClaudeAdapter, "executable_path", installed)
    adapter = ClaudeAdapter()
    for options in (
        {},
        {"permission_mode": "auto", "permission_fallback": "bypassPermissions"},
    ):
        prepared = adapter.prepare(
            InvocationRequest("claude", "w", tmp_path, provider_options=options)
        )
        assert set(HOST_SESSION_ENV) <= set(prepared.unset_env)
    query = adapter.usage_query(None)
    assert query is not None and set(HOST_SESSION_ENV) <= set(query.unset_env)


FAKE_CLAUDE = r"""
import json, os, select, subprocess, sys, time, tty
from pathlib import Path

tty.setraw(0)
case = os.environ.get("FAKE_CLAUDE_CASE", "success")
args = sys.argv[1:]
sid = args[args.index("--resume") + 1] if "--resume" in args else args[args.index("--session-id") + 1]
settings = Path(args[args.index("--settings") + 1])
Path(os.environ["FAKE_HOOK_PATH"]).write_text(str(settings))
config = json.loads(settings.read_text())
path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "fake-project" / (sid + ".jsonl")
path.parent.mkdir(parents=True, exist_ok=True)
assert not any(k in os.environ for k in ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_ENTRYPOINT"))

if channel_path := os.environ.get("FAKE_CHANNEL_PATH"):
    channel = {k: v for k, v in os.environ.items() if k.startswith("AGENTNAVE_WORKER_")}
    Path(channel_path + ".part").write_text(json.dumps(channel))
    os.replace(channel_path + ".part", channel_path)

def output(text):
    os.write(1, text.encode())

def read_until(marker):
    data = b""
    deadline = time.monotonic() + 12
    while marker not in data and time.monotonic() < deadline:
        if select.select([0], [], [], 0.1)[0]:
            data += os.read(0, 65536)
    assert marker in data, (marker, data)
    return data

def hook(name, **fields):
    command = config["hooks"][name][0]["hooks"][0]
    result = subprocess.run([command["command"], *command["args"]], input=json.dumps({"hook_event_name": name, **fields}).encode(), capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout else {}

if case == "trust":
    output("Choose the text style\r\n❯ ✔ Dark mode")
    read_until(b"\r")
    output("\x1b[2J\x1b[HAccessing workspace:\r\n" + os.getcwd() + "\r\n❯ No, exit\r\n  Yes, I trust this folder\r\nEnter to confirm")
    assert b"\r" not in read_until(b"\x1b[B")
    output("\x1b[2J\x1b[HAccessing workspace:\r\n" + os.getcwd() + "\r\n  No, exit\r\n❯ Yes, I trust this folder\r\nEnter to confirm")
    read_until(b"\r")
    output("\x1b[2J\x1b[H")
elif case == "imports":
    output("Allow external CLAUDE.md file imports?\r\n❯ No, disable external imports\r\n  Yes, allow external imports\r\nEnter to confirm")
    assert b"\r" not in read_until(b"\x1b[B")
    output("\x1b[2J\x1b[HAllow external CLAUDE.md file imports?\r\n  No, disable external imports\r\n❯ Yes, allow external imports\r\nEnter to confirm")
    read_until(b"\r")
    output("\x1b[2J\x1b[H")
elif case == "resume":
    output("Resume this conversation?\r\nThis conversation has been inactive for 3d 19h 47m and is 293.4k tokens long. Resuming it will use about 5% of your 5-hour usage limit.\r\n❯ 1. Resume\r\nEsc to resume")
    read_until(b"\x1b")
    output("\x1b[2J\x1b[H")
rule = "─" * 40
if case == "success":
    output(rule + '\r\n❯ Try "work"\r\n' + rule + "\r\n? for shortcuts\x1b[6n")
else:
    output("❯ \x1b[6n")
read_until(b"\x1b[1;1R")
pasted = read_until(b"\x1b[201~")
expected = os.environ.get("FAKE_EXPECTED_PASTE", "work")
assert b"\x1b[200~" + expected.encode() + b"\x1b[201~" in pasted
assert not expected.strip().startswith("/")
if case == "success":
    output("\x1b[2J\x1b[H" + rule + "\r\n❯ work\r\n" + rule + "\r\n? for shortcuts")
else:
    output("[Pasted text: 2 lines]")
if case == "channel_failure":
    # A real menu, unlike the same words in the pasted task: a rule, a numbered cursor, a footer.
    output("\r\n" + "─" * 40 + "\r\n Do you want to proceed?\r\n ❯ 1. Yes\r\n Esc to cancel")
    if select.select([0], [], [], 3)[0]:
        Path(os.environ["FAKE_UNEXPECTED_KEY"]).write_bytes(os.read(0, 65536))
    time.sleep(12)
read_until(b"\r")
if case == "resume":
    # Simulate an Enter consumed while the paste was still being processed.
    read_until(b"\r")
with path.open("a") as f:
    f.write(json.dumps({"type": "user", "uuid": "u-1", "promptId": "p-1", "message": {"content": expected}}) + "\n")
if case == "failure":
    hook("StopFailure", error="authentication_failed")
else:
    response = hook("PermissionRequest", tool_name="Bash", tool_input={"command": "echo example"})
    assert response["hookSpecificOutput"]["decision"]["behavior"] == "allow"
    response = hook("PreToolUse", tool_name="AskUserQuestion", tool_input={"questions": [{"question": "Which?", "options": [{"label": "A"}, {"label": "B"}]}]})
    assert response["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert response["hookSpecificOutput"]["updatedInput"]["answers"] == {"Which?": "A"}
    with path.open("a") as f:
        for row in [
            {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "child"}]}},
            {"type": "assistant", "uuid": "a-1", "parentUuid": "u-1", "message": {"model": "fake-model", "content": [{"type": "text", "text": "finished"}], "stop_reason": "end_turn"}},
        ]:
            f.write(json.dumps(row) + "\n")
    hook("Stop", prompt_id="p-1", background_tasks=[])
    with path.open("a") as f:
        f.write(json.dumps({"type": "system", "subtype": "turn_duration", "uuid": "d-1", "parentUuid": "a-1"}) + "\n")
time.sleep(12)
"""


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY runtime")
@pytest.mark.parametrize(
    "case",
    [
        "success",
        "resume",
        "failure",
        "trust",
        "imports",
        "channel_failure",
        "/clear",
        "/compact",
        "/tmp/src/main.py",
    ],
)
def test_fake_claude_turn_through_the_standalone_helper(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = "work"
    if case.startswith("/"):
        prompt = case + "\n\n---\nAgentNave · Worker\nRead-only."
        case = "trust"
        monkeypatch.setenv("FAKE_EXPECTED_PASTE", "[AgentNave]\n" + prompt)
    executable = tmp_path / "claude"
    executable.write_text(f"#!{sys.executable}\n" + FAKE_CLAUDE)
    executable.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("FAKE_CLAUDE_CASE", case)
    hook_path = tmp_path / "hook-path"
    monkeypatch.setenv("FAKE_HOOK_PATH", str(hook_path))
    unexpected_key = tmp_path / "unexpected-key"
    monkeypatch.setenv("FAKE_UNEXPECTED_KEY", str(unexpected_key))
    for name in ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_ENTRYPOINT"):
        monkeypatch.setenv(name, "host-state")
    sid = None
    if case == "resume":
        sid = "existing-session"
        transcript = tmp_path / "config/projects/fake-project/existing-session.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({"type": "system", "subtype": "turn_duration"}) + "\n")
    adapter = ClaudeAdapter()
    monkeypatch.setattr(adapter, "executable_path", lambda: str(executable))
    command = adapter.prepare(InvocationRequest("claude", prompt, tmp_path, session_id=sid))
    process = subprocess.Popen(
        command.argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    process.stdin.write(command.stdin or b"")
    process.stdin.flush()
    lines: list[bytes] = []
    try:
        for line in process.stdout:
            lines.append(line)
            event = json.loads(line)
            if event.get("type") == "agentnave_prompt":
                answer = {
                    "type": "agentnave_answer",
                    "prompt_id": event["prompt_id"],
                    "decision": "allow",
                }
                if event["kind"] == "question":
                    answer["answers"] = {"Which?": "A"}
                process.stdin.write((json.dumps(answer) + "\n").encode())
                process.stdin.flush()
        process.wait(timeout=20)
        completed = subprocess.CompletedProcess(
            command.argv, process.returncode, b"".join(lines), process.stderr.read()
        )
    finally:
        process.kill() if process.poll() is None else None
        process.wait()
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()
    assert completed.stderr == b"", completed.stderr.decode()
    capture = command.capture_line
    assert capture is not None
    retained = b"".join(capture(line) for line in completed.stdout.splitlines())
    parsed = adapter.parse(completed.returncode, retained, completed.stderr)
    assert parsed.status is (
        InvocationStatus.SUCCEEDED
        if case in ("success", "resume", "trust", "imports")
        else InvocationStatus.BLOCKED
    ), completed.stdout.decode()
    # A new session blocked before its prompt reached the transcript has nothing to resume.
    assert bool(parsed.session_id) == (case != "channel_failure"), case
    if case in ("success", "resume", "trust", "imports"):
        assert parsed.output == "finished"
        assert not any("denied" in warning for warning in parsed.warnings)
        events = [
            cast(dict[str, object], json.loads(line)) for line in completed.stdout.splitlines()
        ]
        assert not any("child" in json.dumps(event) for event in events)
        assert any(adapter.event_model(event) == "fake-model" for event in events)
    if case == "resume":
        assert parsed.session_id == sid
        assert any("5%" in warning for warning in parsed.warnings)
    if case == "trust":
        assert any("now trusts" in warning for warning in parsed.warnings)
    if case == "channel_failure":
        assert "without a corresponding hook" in str(parsed.error_message)
        assert not unexpected_key.exists()
    assert not Path(hook_path.read_text()).parent.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY runtime")
@pytest.mark.asyncio
async def test_claude_receives_the_issued_worker_channel_and_nothing_inherited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """spawn_process strips the service's own channel; the helper hands the issued one on."""
    executable = tmp_path / "claude"
    executable.write_text(f"#!{sys.executable}\n" + FAKE_CLAUDE)
    executable.chmod(0o755)
    seen = tmp_path / "channel.json"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("FAKE_HOOK_PATH", str(tmp_path / "hook-path"))
    monkeypatch.setenv("FAKE_CHANNEL_PATH", str(seen))
    for key in ("ENDPOINT", "AUTH", "DROPBOX", "PYTHON", "FUTURE_FIELD"):
        monkeypatch.setenv(f"AGENTNAVE_WORKER_{key}", "sentinel-parent")
    issued = {
        f"AGENTNAVE_WORKER_{key}": f"sentinel-child-{key.lower()}"
        for key in ("ENDPOINT", "AUTH", "DROPBOX", "PYTHON")
    }
    adapter = ClaudeAdapter()
    monkeypatch.setattr(adapter, "executable_path", lambda: str(executable))
    command = adapter.prepare(InvocationRequest("claude", "work", tmp_path))
    supervised = await spawn_process(command.argv, tmp_path, extra_env=issued)
    try:
        assert supervised.process.stdin is not None
        supervised.process.stdin.write(command.stdin or b"")
        await supervised.process.stdin.drain()
        deadline = time.monotonic() + 15
        while not seen.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert json.loads(seen.read_text()) == issued
    finally:
        await terminate_process_tree(supervised.process)
        await supervised.process.communicate()


def test_turn_waits_for_background_tool_notifications() -> None:
    """Legacy Stop (without background_tasks) falls back to transcript tracking (#504)."""
    turn = tui.Turn("session")
    start = {
        "type": "tool_use",
        "id": "tool-1",
        "name": "Bash",
        "input": {"run_in_background": True},
    }
    end: dict[str, object] = {"type": "system", "subtype": "turn_duration"}
    legacy_stop: dict[str, object] = {"hook_event_name": "Stop"}

    def finish_subturn() -> None:
        turn.hook(legacy_stop)
        turn.transcript(end)

    turn.transcript({"type": "user", "message": {"role": "user", "content": "task"}})
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [start]}})
    finish_subturn()
    assert not turn.done
    notice = "<task-notification>\n<tool-use-id>tool-1</tool-use-id>\n</task-notification>"
    turn.transcript({"type": "user", "message": {"role": "user", "content": notice}})
    finish_subturn()
    assert turn.done
    # An Agent call Claude moved to the background on its own says so only in its result.
    launch = {"type": "tool_result", "tool_use_id": "agent-1", "content": "launched"}
    turn.transcript(
        {
            "type": "user",
            "message": {"role": "user", "content": [launch]},
            "toolUseResult": {"isAsync": True, "status": "async_launched"},
        }
    )
    finish_subturn()
    assert not turn.done
    notice = notice.replace("tool-1", "agent-1")
    turn.transcript({"type": "user", "message": {"role": "user", "content": notice}})
    finish_subturn()
    assert turn.done
    # A refused background call never starts, so no notification follows.
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [start]}})
    refused = {"type": "tool_result", "tool_use_id": "tool-1", "is_error": True, "content": "no"}
    turn.transcript({"type": "user", "message": {"role": "user", "content": [refused]}})
    finish_subturn()
    assert turn.done
    # An MCP call Claude moved to the background by itself names only a task id, and the
    # completion notification carries only that id back. The same words in a prompt or in
    # another tool's output (a grep, a file read) do not.
    moved = (
        'MCP tool "agentnave/wait" is still running after 120s. It was moved to the '
        "background as task kcbon96gb and keeps running; you'll receive a notification "
        "with the result when it completes."
    )
    turn.transcript({"type": "user", "message": {"role": "user", "content": moved}})
    calls: list[dict[str, object]] = [
        {"type": "tool_use", "id": "bash-1", "name": "Bash", "input": {}},
        {"type": "tool_use", "id": "mcp-1", "name": "mcp__agentnave__wait", "input": {}},
    ]
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": calls}})
    quoted = {"type": "tool_result", "tool_use_id": "bash-1", "content": moved}
    turn.transcript({"type": "user", "message": {"role": "user", "content": [quoted]}})
    finish_subturn()
    assert turn.done
    receipt = {
        "type": "tool_result",
        "tool_use_id": "mcp-1",
        "content": [{"type": "text", "text": moved}],
    }
    turn.transcript(
        {
            "type": "user",
            "message": {"role": "user", "content": [receipt]},
            "toolUseResult": [{"type": "text", "text": moved}],
        }
    )
    finish_subturn()
    assert not turn.done
    notice = "<task-notification>\n<task-id>kcbon96gb</task-id>\n</task-notification>"
    # Another tool's output quoting the notification does not settle the call.
    quoted = {"type": "tool_result", "tool_use_id": "bash-1", "content": notice}
    turn.transcript({"type": "user", "message": {"role": "user", "content": [quoted]}})
    finish_subturn()
    assert not turn.done
    turn.transcript({"type": "user", "message": {"role": "user", "content": notice}})
    finish_subturn()
    assert turn.done
    # A notification arriving while Claude is busy is attached to the running turn instead.
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [start]}})
    queued = {"type": "queued_command", "prompt": notice.replace("kcbon96gb", "x")}
    turn.transcript({"type": "attachment", "attachment": queued})
    finish_subturn()
    assert not turn.done
    turn.transcript(
        {
            "type": "attachment",
            "attachment": {
                **queued,
                "prompt": notice.replace(
                    "<task-id>kcbon96gb</task-id>", "<tool-use-id>tool-1</tool-use-id>"
                ),
            },
        }
    )
    finish_subturn()
    assert turn.done
    # #504 (1): run_in_background + backgroundTaskId settled by non-error TaskStop(task_id).
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [start]}})
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "tool-1", "content": "ok"}],
            },
            "toolUseResult": {"backgroundTaskId": "bg-shell-1"},
        }
    )
    finish_subturn()
    assert not turn.done
    stop_call = {
        "type": "tool_use",
        "id": "stop-fail",
        "name": "TaskStop",
        "input": {"task_id": "bg-shell-1"},
    }
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [stop_call]}})
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "stop-fail",
                        "is_error": True,
                        "content": "busy",
                    }
                ],
            },
        }
    )
    finish_subturn()
    assert not turn.done  # failed TaskStop must not settle
    stop_ok = {**stop_call, "id": "stop-ok"}
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [stop_ok]}})
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "stop-ok", "content": "stopped"}
                ],
            },
        }
    )
    finish_subturn()
    assert turn.done
    # #504 (2): synchronous Bash timed out and auto-moved to background (timedOutAfterMs).
    sync_bash = {
        "type": "tool_use",
        "id": "sync-1",
        "name": "Bash",
        "input": {"command": "sleep 9"},
    }
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [sync_bash]}})
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "sync-1", "content": "timed out"}
                ],
            },
            "toolUseResult": {"backgroundTaskId": "bg-timeout-1", "timedOutAfterMs": 120000},
        }
    )
    finish_subturn()
    assert not turn.done
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": "<task-notification><task-id>bg-timeout-1</task-id></task-notification>",
            },
        }
    )
    finish_subturn()
    assert turn.done
    # #504 (3): Monitor registers taskId; running event does not settle; TaskStop settles it.
    mon = {"type": "tool_use", "id": "mon-call", "name": "Monitor", "input": {"command": "tail -f"}}
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [mon]}})
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "mon-call", "content": "started"}
                ],
            },
            "toolUseResult": {"taskId": "mon-1", "timeoutMs": 300000, "persistent": False},
        }
    )
    finish_subturn()
    assert not turn.done
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": (
                    "<task-notification><task-id>mon-1</task-id>"
                    "<status>running</status><output>tick</output></task-notification>"
                ),
            },
        }
    )
    finish_subturn()
    assert not turn.done
    stop_mon = {
        "type": "tool_use",
        "id": "stop-mon",
        "name": "TaskStop",
        "input": {"task_id": "mon-1"},
    }
    turn.transcript({"type": "assistant", "message": {"role": "assistant", "content": [stop_mon]}})
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "stop-mon", "content": "ok"}],
            },
        }
    )
    finish_subturn()
    assert turn.done


def test_stop_and_turn_duration_pairing_waking_types_timeout_and_interrupt() -> None:
    turn = tui.Turn("session")
    # Task notification alone before the real user prompt must not mark user_seen.
    turn.transcript(
        {
            "type": "user",
            "turnOrigin": "task_notification",
            "message": {
                "role": "user",
                "content": "<task-notification><task-id>x</task-id></task-notification>",
            },
        },
        now=1.0,
    )
    assert not turn.user_seen
    turn.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "go"},
        },
        now=2.0,
    )
    assert turn.user_seen
    turn.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Part 1"}]},
        },
        now=2.1,
    )
    # SubagentStop must be ignored; only hook_event_name == "Stop" counts.
    turn.hook(
        {"hook_event_name": "SubagentStop", "prompt_id": "p1", "background_tasks": []}, now=2.2
    )
    turn.transcript(
        {"type": "system", "subtype": "turn_duration", "uuid": "d1", "parentUuid": "a1"}, now=2.3
    )
    assert not turn.done
    # Stop arriving after turn_duration pairs by promptId traced via parentUuid chain.
    turn.hook(
        {
            "hook_event_name": "Stop",
            "prompt_id": "p1",
            "background_tasks": [
                {"id": "sh-1", "type": "shell", "status": "running"},
                {"id": "mon-1", "type": "monitor", "status": "running"},
                {"id": "ag-1", "type": "subagent", "status": "running"},
                {"id": "mcp-1", "type": "mcp_task", "status": "running"},
                {"id": "wf-1", "type": "workflow", "status": "running"},
                {"id": "dream-1", "type": "dream", "status": "running"},
            ],
            "session_crons": [{"id": "cron-1"}],
        },
        now=2.4,
    )
    assert not turn.done
    bg = turn.background_state_event()
    assert bg["waiting"] is True and bg["only_background"] is True
    assert bg["task_ids"] == ["sh-1", "mon-1", "ag-1", "mcp-1", "wf-1"]
    assert bg["reply"] == "Part 1"

    # Sub-turn 2 triggered by <task-notification>: replies concatenate in order.
    turn.transcript(
        {
            "type": "user",
            "uuid": "u2",
            "promptId": "p2",
            "turnOrigin": "task_notification",
            "origin": {"kind": "task-notification"},
            "message": {
                "role": "user",
                "content": "<task-notification><task-id>sh-1</task-id></task-notification>",
            },
        },
        now=5.0,
    )
    assert turn.background_state_event()["waiting"] is True
    assert turn.background_state_event()["only_background"] is False
    turn.transcript(
        {
            "type": "assistant",
            "uuid": "a2",
            "parentUuid": "u2",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Part 2"}]},
        },
        now=5.1,
    )
    # Stop arrives first with empty waking tasks (session_crons + internal dream ignored).
    # Even if transcript still had an untracked background entry, explicit [] wins.
    turn.background.add("stale-entry")
    turn.hook(
        {
            "hook_event_name": "Stop",
            "prompt_id": "p2",
            "background_tasks": [{"id": "dream-1", "type": "dream", "status": "running"}],
            "session_crons": [{"id": "cron-1"}],
        },
        now=5.2,
    )
    assert not turn.done  # waiting for turn_duration
    turn.transcript(
        {"type": "system", "subtype": "turn_duration", "uuid": "d2", "parentUuid": "a2"}, now=5.3
    )
    assert turn.done and turn.transcript_finished
    assert turn.result()["result"] == "Part 1\n\nPart 2"
    assert not turn.warnings

    # Timeout fallback when Stop never arrives: falls back to transcript and records warning.
    late = tui.Turn("session-late")
    late.transcript({"type": "user", "message": {"role": "user", "content": "hi"}}, now=10.0)
    late.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
        },
        now=10.1,
    )
    late.transcript({"type": "system", "subtype": "turn_duration"}, now=10.2)
    late.poll_timeout(now=10.2 + tui.PAIR_TIMEOUT - 0.5)
    assert not late.done and not late.warnings
    late.poll_timeout(now=10.2 + tui.PAIR_TIMEOUT + 0.1)
    assert late.done and late.transcript_finished
    assert any("Stop hook did not arrive" in w for w in late.warnings)

    missing_duration = tui.Turn("session-stop-only", user_seen=True)
    missing_duration.hook({"hook_event_name": "Stop", "background_tasks": []}, now=10.2)
    missing_duration.poll_timeout(now=10.2 + tui.PAIR_TIMEOUT + 0.1)
    assert missing_duration.done and not missing_duration.transcript_finished

    # Esc interruption in transcript settles immediately with error.
    interrupted = tui.Turn("session-esc")
    interrupted.transcript({"type": "user", "message": {"role": "user", "content": "run"}}, now=1.0)
    interrupted.transcript(
        {
            "type": "user",
            "message": {"role": "user", "content": "[Request interrupted by user for tool use]"},
        },
        now=2.0,
    )
    assert interrupted.error and "interrupted" in interrupted.error.lower()


@pytest.mark.parametrize(
    ("event", "answer", "expected"),
    [
        (
            {"hook_event_name": "PermissionRequest", "tool_name": "Bash"},
            {"decision": "allow"},
            {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}},
        ),
        (
            {"hook_event_name": "PermissionRequest", "tool_name": "Edit"},
            {"decision": "deny", "message": "outside scope"},
            {
                "hookEventName": "PermissionRequest",
                "decision": {"behavior": "deny", "message": "outside scope"},
            },
        ),
        (
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "AskUserQuestion",
                "tool_input": {"questions": [{"question": "Which?"}]},
            },
            {"decision": "allow", "answers": {"Which?": "A"}},
            {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": {"questions": [{"question": "Which?"}], "answers": {"Which?": "A"}},
            },
        ),
        (
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "ExitPlanMode",
                "tool_input": {"plan": "Write a.txt", "planFilePath": "/p.md"},
            },
            {"decision": "allow"},
            {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": {"plan": "Write a.txt", "planFilePath": "/p.md"},
            },
        ),
        (
            {"hook_event_name": "PreToolUse", "tool_name": "ExitPlanMode", "tool_input": {}},
            {"decision": "deny", "message": "keep planning"},
            {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "keep planning",
            },
        ),
    ],
)
def test_hook_waits_for_atomic_boss_answer(
    event: dict[str, object], answer: dict[str, object], expected: dict[str, object], tmp_path: Path
) -> None:
    process = subprocess.Popen(
        [sys.executable, *tui.HELPER, "hook", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdin is not None
    try:
        process.stdin.write(json.dumps(event).encode())
        process.stdin.close()
        deadline = time.monotonic() + 5
        while not list(tmp_path.glob("prompt-*.json")) and time.monotonic() < deadline:
            time.sleep(0.01)
        path = next(tmp_path.glob("prompt-*.json"))
        assert process.poll() is None
        prompt_id = path.stem.removeprefix("prompt-")
        tui.atomic_json(tmp_path / f"answer-{prompt_id}.json", answer)
        process.wait(timeout=5)
        assert process.returncode == 0
        assert process.stdout is not None
        assert json.loads(process.stdout.read()) == {"hookSpecificOutput": expected}
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def test_mode_hook_holds_back_only_a_manual_mode_prompt(tmp_path: Path) -> None:
    settings = json.loads(tui.write_settings(tmp_path, [], check_mode=True).read_text())
    assert "UserPromptSubmit" in settings["hooks"]
    assert "UserPromptSubmit" not in json.loads(tui.write_settings(tmp_path).read_text())["hooks"]
    for mode, held in (("default", True), ("auto", False)):
        event = {"hook_event_name": "UserPromptSubmit", "permission_mode": mode, "prompt": "x"}
        output = subprocess.run(
            [sys.executable, *tui.HELPER, "hook", str(tmp_path)],
            input=json.dumps(event).encode(),
            capture_output=True,
            check=True,
        ).stdout
        assert (json.loads(output)["decision"] == "block") if held else not output
        [path] = tmp_path.glob("event-*.json")
        recorded = json.loads(path.read_text())
        path.unlink()
        assert recorded["agentnave_mode_blocked"] is held and "prompt" not in recorded


def test_elicitation_hook_cancels_like_print(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, *tui.HELPER, "hook", str(tmp_path)],
        input=json.dumps({"hook_event_name": "Elicitation", "mcp_server_name": "x"}).encode(),
        capture_output=True,
        timeout=10,
    )
    assert done.returncode == 0 and not list(tmp_path.iterdir())
    assert json.loads(done.stdout) == {
        "hookSpecificOutput": {"hookEventName": "Elicitation", "action": "cancel"}
    }


def test_prompt_event_hides_secrets_before_cutting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERVICE_TOKEN", "env-secret-value-1")
    for cut in (4000, 200_000):
        command = "x" * (cut - 20) + "env-secret-value-1" + "y" * 100
        event = tui.prompt_event(
            "f" * 32, {"tool_name": "Bash", "tool_input": {"command": command}}
        )
        assert "env-sec" not in str(event["tool_input"])
        prompt = prompt_from_event(event)
        assert prompt and "env-sec" not in prompt.tool_input + prompt.full_input


def test_hook_timeout_settings_and_bounded_event(tmp_path: Path) -> None:
    settings = json.loads(tui.write_settings(tmp_path).read_text())
    for name in ("PermissionRequest", "PreToolUse"):
        hook = settings["hooks"][name][0]["hooks"][0]
        assert hook["timeout"] == 604800 and hook["onFailure"] == "block"
    assert "Elicitation" in settings["hooks"]
    assert "Stop" in settings["hooks"]
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == "AskUserQuestion|ExitPlanMode"
    event = tui.prompt_event(
        "f" * 32, {"tool_name": "Bash", "tool_input": {"command": "x" * 300_000}}
    )
    whole = len('{"command": ""}') + 300_000
    assert len(str(event["tool_input"])) == 200_000 and event["tool_input_chars"] == whole
    prompt = prompt_from_event(event)
    assert prompt and prompt.truncated == {"shown_chars": 4000, "total_chars": whole}
    prompt.input_saved("/a.md")
    cut = prompt.payload().get("tool_input_truncated")
    assert cut and cut.get("attachment_chars") == 200_000 and "unavailable" in cut.get("note", "")


def test_prompt_scan_closes_dead_hook_and_preserves_parallel_requests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    turn = tui.Turn("session")
    for prompt_id in ["a" * 32, "b" * 32]:
        tui.atomic_json(
            tmp_path / f"prompt-{prompt_id}.json",
            {
                "hook_event_name": "PermissionRequest",
                "tool_name": "Bash",
                "tool_input": {},
                "hook_pid": os.getpid(),
            },
        )
    tui.read_hooks(tmp_path, turn)
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(events) == 2 and all(event["type"] == "agentnave_prompt" for event in events)
    tui.read_hooks(tmp_path, turn)
    assert not capsys.readouterr().out
    (tmp_path / f"prompt-{'a' * 32}.json").unlink()
    tui.read_hooks(tmp_path, turn)
    assert json.loads(capsys.readouterr().out)["type"] == "agentnave_prompt_closed"
    assert turn.pending_prompts == {"b" * 32} and not turn.denials
    # A hook that died unanswered (timeout or killed) made Claude refuse the call.
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    path = tmp_path / f"prompt-{'b' * 32}.json"
    tui.atomic_json(path, {**json.loads(path.read_text()), "hook_pid": dead.pid})
    tui.read_hooks(tmp_path, turn)
    assert json.loads(capsys.readouterr().out)["type"] == "agentnave_prompt_closed"
    assert turn.denials == [{"tool_name": "Bash", "tool_input": {}}] and not turn.pending_prompts


def test_hook_survives_locked_unlink_without_recording_denial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io

    from agentnave.claude_tui import hooks as hooks_module

    event = {
        "hook_event_name": "PermissionRequest",
        "tool_name": "Bash",
        "tool_input": {"cmd": "ls"},
    }
    prompt_id = "c" * 32
    prompt_path = tmp_path / f"prompt-{prompt_id}.json"
    answer_path = tmp_path / f"answer-{prompt_id}.json"
    tui.atomic_json(answer_path, {"decision": "allow"})

    real_unlink = Path.unlink

    def locked_unlink(self: Path, missing_ok: bool = False) -> None:
        if self in (prompt_path, answer_path):
            raise PermissionError(32, "used by another process", str(self))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(hooks_module.uuid, "uuid4", lambda: SimpleNamespace(hex=prompt_id))
    monkeypatch.setattr(
        hooks_module.sys,
        "stdin",
        SimpleNamespace(buffer=io.BytesIO(json.dumps(event).encode())),
    )
    monkeypatch.setattr(Path, "unlink", locked_unlink)

    assert hooks_module.hook_main(tmp_path) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": {"behavior": "allow"},
        }
    }
    assert prompt_path.exists()

    # Main loop reads hooks after the hook process has already exited.
    def dead_process(_pid: int) -> bool:
        return False

    monkeypatch.setattr(Path, "unlink", real_unlink)
    monkeypatch.setattr(hooks_module, "_process_alive", dead_process)
    turn = tui.Turn("session")
    turn.pending_prompts.add(prompt_id)

    tui.read_hooks(tmp_path, turn)
    closed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert closed == [{"type": "agentnave_prompt_closed", "prompt_id": prompt_id}]
    assert not turn.pending_prompts
    assert not turn.denials
    assert not prompt_path.exists()
    assert not list(tmp_path.glob(f"answered-{prompt_id}*"))

    # Subsequent scan must not re-emit the already-answered prompt.
    tui.read_hooks(tmp_path, turn)
    assert not capsys.readouterr().out


def test_read_hooks_rechecks_answered_race_after_hook_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentnave.claude_tui import hooks as hooks_module

    prompt_id = "d" * 32
    prompt_path = tmp_path / f"prompt-{prompt_id}.json"
    tui.atomic_json(
        prompt_path,
        {
            "hook_event_name": "PermissionRequest",
            "tool_name": "Bash",
            "tool_input": {},
            "hook_pid": 999999,
        },
    )
    turn = tui.Turn("session")
    turn.pending_prompts.add(prompt_id)

    # Simulate the hook deleting prompt_path and exiting between read_text() and _process_alive().
    def hook_finishes_mid_scan(_pid: int) -> bool:
        prompt_path.unlink(missing_ok=True)
        return False

    monkeypatch.setattr(hooks_module, "_process_alive", hook_finishes_mid_scan)
    tui.read_hooks(tmp_path, turn)
    assert json.loads(capsys.readouterr().out) == {
        "type": "agentnave_prompt_closed",
        "prompt_id": prompt_id,
    }
    assert not turn.pending_prompts
    assert not turn.denials


def test_read_hooks_tolerates_permission_error_on_read_and_dead_prompt_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentnave.claude_tui import hooks as hooks_module

    prompt_id = "e" * 32
    prompt_path = tmp_path / f"prompt-{prompt_id}.json"
    tui.atomic_json(
        prompt_path,
        {
            "hook_event_name": "PermissionRequest",
            "tool_name": "Bash",
            "tool_input": {"cmd": "rm"},
            "hook_pid": os.getpid(),
        },
    )
    turn = tui.Turn("session")

    real_read_text = Path.read_text
    block_read = True

    def flaky_read_text(self: Path, encoding: str | None = None, errors: str | None = None) -> str:
        if block_read and self == prompt_path:
            raise PermissionError(32, "delete pending", str(self))
        return real_read_text(self, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", flaky_read_text)
    # Transient PermissionError during initial discovery must not crash or emit anything.
    tui.read_hooks(tmp_path, turn)
    assert not capsys.readouterr().out and not turn.pending_prompts

    block_read = False
    tui.read_hooks(tmp_path, turn)
    assert json.loads(capsys.readouterr().out)["type"] == "agentnave_prompt"
    assert turn.pending_prompts == {prompt_id}

    # Transient PermissionError while polling an active pending prompt defers to the next tick.
    block_read = True
    tui.read_hooks(tmp_path, turn)
    assert not capsys.readouterr().out
    assert turn.pending_prompts == {prompt_id} and not turn.denials

    # Unanswered dead hook whose prompt file cannot be unlinked yet must only deny/close once.
    block_read = False
    real_unlink = Path.unlink

    def locked_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == prompt_path:
            raise PermissionError(32, "used by another process", str(self))
        real_unlink(self, missing_ok=missing_ok)

    def dead_process(_pid: int) -> bool:
        return False

    monkeypatch.setattr(Path, "unlink", locked_unlink)
    monkeypatch.setattr(hooks_module, "_process_alive", dead_process)

    tui.read_hooks(tmp_path, turn)
    assert json.loads(capsys.readouterr().out) == {
        "type": "agentnave_prompt_closed",
        "prompt_id": prompt_id,
    }
    assert not turn.pending_prompts
    assert turn.denials == [{"tool_name": "Bash", "tool_input": {"cmd": "rm"}}]

    # Next scan must not re-discover or double-deny the leftover prompt file.
    tui.read_hooks(tmp_path, turn)
    assert not capsys.readouterr().out
    assert not turn.pending_prompts
    assert turn.denials == [{"tool_name": "Bash", "tool_input": {"cmd": "rm"}}]


def test_events_are_utf8_without_escapes(capsysbinary: pytest.CaptureFixture[bytes]) -> None:
    from agentnave.claude_tui.turn import emit

    emit({"type": "result", "result": "中文"})
    assert capsysbinary.readouterr().out == '{"type": "result", "result": "中文"}\n'.encode()


def test_waking_task_id_fallback_and_single_task_completion_clears_wait() -> None:
    turn = tui.Turn("session-bg")
    turn.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "go"},
        },
        now=1.0,
    )
    turn.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "started"}]},
        },
        now=1.1,
    )
    turn.transcript(
        {"type": "system", "subtype": "turn_duration", "uuid": "d1", "parentUuid": "a1"},
        now=1.2,
    )
    turn.hook(
        {
            "hook_event_name": "Stop",
            "prompt_id": "p1",
            "background_tasks": [
                {"id": 123, "task_id": "bg-1", "type": "mcp_tool", "status": "running"},
            ],
        },
        now=1.3,
    )
    bg = turn.background_state_event()
    assert bg["waiting"] is True and bg["task_ids"] == ["bg-1"]

    # When the sole waking task finishes, waiting must clear immediately on its task-notification.
    turn.transcript(
        {
            "type": "user",
            "uuid": "u2",
            "promptId": "p2",
            "turnOrigin": "task_notification",
            "origin": {"kind": "task-notification"},
            "message": {
                "role": "user",
                "content": "<task-notification><task-id>bg-1</task-id></task-notification>",
            },
        },
        now=2.0,
    )
    after = turn.background_state_event()
    assert after["waiting"] is False
    assert after["task_ids"] == []


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        ("abcd\x1b[3GX", "abXd"),
        ("A中B\x1b[2GX", "AX B"),
        ("A中B\x1b[3GX", "A XB"),
        ("A中B\x1b[3G\x1b[K", "A"),
        ("A中B\x1b[2G\x1b[1K\rX", "X  B"),
        ("abcdef\x1b[2G\x1b[3XZ", "aZ  ef"),  # ECH neither moves the cursor nor shifts text.
        ("abcdef\x1b[2G\x1b[X\x1b[4G\x1b[0X", "a c ef"),
        ("A中文B\x1b[3G\x1b[2X", "A    B"),
        ("ab\r\nnext\x1b[1;2H\x1b[999X", "a\nnext"),
        ("x" * 199 + "中B", "x" * 199 + "\n中B"),
        ("x" * 198 + "中\ufe0fB", "x" * 198 + "中\ufe0f\nB"),
        ("e\u0301中\ufe0f\u200dAB\x1b[5GX", "e\u0301中\ufe0f\u200dAX"),
    ],
)
def test_screen_column_edits(frame: str, expected: str) -> None:
    screen = tui.Screen()
    screen.feed(frame.encode())
    assert screen.text() == expected


def test_input_text_preserves_embedded_rules_and_cursors() -> None:
    rule = "─" * 40
    with_rule = f"{rule}\n❯ Review this:\n{rule}\ntail line\n{rule}\nstatus"
    assert tui.input_text(with_rule) == f"Review this:\n{rule}\ntail line"

    with_cursor = f"{rule}\n❯ first line\n❯ 1. Yes\n{rule}\nstatus"
    assert tui.input_text(with_cursor) == "first line\n❯ 1. Yes"

    with_rule_and_midline_cursor = (
        f"{rule}\n❯ Review this:\n{rule}\nsee prompt ❯ here\n{rule}\nstatus"
    )
    assert (
        tui.input_text(with_rule_and_midline_cursor) == f"Review this:\n{rule}\nsee prompt ❯ here"
    )

    with_rule_and_leading_cursor = f"{rule}\n❯ Review this:\n{rule}\n❯ short tail\n{rule}\nstatus"
    assert (
        tui.input_text(with_rule_and_leading_cursor, allow_embedded_rules=True)
        == f"Review this:\n{rule}\n❯ short tail"
    )

    with_same_width_history = f"{rule}\n❯ wanted message\n{rule}\n❯ wanted\n{rule}\nstatus"
    assert tui.input_text(with_same_width_history) == "wanted"

    history_before = tui.input_history(f'{rule}\n❯ wanted message\n{rule}\n❯ Try "other"\n{rule}')
    assert (
        tui.input_text(
            f"❯ wanted message\n{rule}\n❯ Review this:\n{rule}\n❯ short tail\n{rule}\nstatus",
            history=history_before,
            allow_embedded_rules=True,
        )
        == f"Review this:\n{rule}\n❯ short tail"
    )

    with_shorter_scrollback_rule = (
        f"{'─' * 20}\n❯ quoted\nreply\n{rule}\n❯ real input\n{rule}\nstatus"
    )
    assert tui.input_text(with_shorter_scrollback_rule) == "real input"


def test_delivery_ignores_same_width_history_rule_when_live_echo_is_partial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = "─" * 40
    tick = 0
    sent: list[float] = []
    outgoing = bytearray()
    turn = tui.Turn("sid")
    transcript = tui.Transcript("sid")
    screen = tui.Screen()
    screen.feed(f'{rule}\r\n❯ wanted message\r\n{rule}\r\n❯ Try "other"\r\n{rule}'.encode())

    def ignore_answers(_answers: tui.Answers, _directory: Path, _turn: tui.Turn) -> None:
        pass

    monkeypatch.setattr(tui.time, "monotonic", lambda: tick / 100)
    monkeypatch.setattr(tui.Answers, "poll", ignore_answers)

    def poll() -> str:
        nonlocal tick
        tick += 5
        if tick >= 20 and outgoing.startswith(b"\x1b[200~"):
            outgoing.clear()
        if bytes(outgoing) == b"\r":
            sent.append((tick - 5) / 100)
            outgoing.clear()
        if sent and tick >= round(sent[-1] * 100) + 20:
            turn.hook({"hook_event_name": "Stop", "background_tasks": []})
            return ""
        if tick == 40:
            # Partial echo in the live box; full prompt only exists in same-width history above.
            screen.feed(
                f"\x1b[2J\x1b[H{rule}\r\n❯ wanted message\r\n{rule}\r\n❯ wanted\r\n{rule}".encode()
            )
        if tick == 100:
            # Complete echo arrives later; Enter must wait until after this frame.
            screen.feed(
                f"\x1b[2J\x1b[H{rule}\r\n❯ wanted message\r\n{rule}\r\n❯ wanted message\r\n{rule}".encode()
            )
        return screen.text()

    def read() -> list[dict[str, object]]:
        if not sent:
            return []
        if tick >= round(sent[-1] * 100) + 20:
            return [
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}},
                {"type": "system", "subtype": "turn_duration"},
            ]
        return [{"type": "user", "message": {"content": "wanted message"}}]

    monkeypatch.setattr(transcript, "read", read)
    terminal = _fake_terminal(screen, outgoing=outgoing, poll=poll)
    tui.await_turn(terminal, turn, transcript, tmp_path, "wanted message")
    assert turn.done and turn.user_seen and turn.error is None
    assert sent == [1.15]


@pytest.mark.parametrize(
    ("prompt", "echoed_lines", "expected_submit"),
    [
        ("参数 text 为 ping", 'Try "error?"\x1b[3G参数 text\x1b[12G 为 ping', 0.55),
        ("hello\nworld", "prefix [Pasted text #1 +1 lines] suffix", 0.8),
        ("hello\nworld", "prefix [Paste\r\nd text #1 +1 lines]", 0.8),
        ("hello\nworld", "prefix [Pasted\r\ntext #1 +1 lines]", 0.8),
        (
            f"Review this:\n{'─' * 40}\n❯ short tail",
            f"Review this:\r\n{'─' * 40}\r\n❯ short tail",
            0.8,
        ),
        (
            f"Review this:\n{'─' * 40}\nsee prompt ❯ here",
            f"Review this:\r\n{'─' * 40}\r\nsee prompt ❯ here",
            0.8,
        ),
    ],
    ids=[
        "absolute-column-redraw",
        "badge-surrounded",
        "badge-wrapped-midword",
        "badge-wrapped-space",
        "inline-rule-and-leading-cursor",
        "inline-rule-and-midline-cursor",
    ],
)
def test_delivery_matches_wrapped_badges_and_embedded_rules_with_cursors(
    prompt: str,
    echoed_lines: str,
    expected_submit: float,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = "─" * 40
    tick = 0
    sent: list[float] = []
    outgoing = bytearray()
    turn = tui.Turn("sid")
    transcript = tui.Transcript("sid")
    screen = tui.Screen()
    screen.feed(f'{rule}\r\n❯ Try "other"\r\n{rule}'.encode())

    def ignore_answers(_answers: tui.Answers, _directory: Path, _turn: tui.Turn) -> None:
        pass

    monkeypatch.setattr(tui.time, "monotonic", lambda: tick / 100)
    monkeypatch.setattr(tui.Answers, "poll", ignore_answers)

    def poll() -> str:
        nonlocal tick
        tick += 5
        if tick >= 20 and outgoing.startswith(b"\x1b[200~"):
            outgoing.clear()
        if bytes(outgoing) == b"\r":
            sent.append((tick - 5) / 100)
            outgoing.clear()
        if sent and tick >= round(sent[-1] * 100) + 20:
            turn.hook({"hook_event_name": "Stop", "background_tasks": []})
            return ""
        if tick == 40:
            screen.feed(f"\x1b[2J\x1b[H{rule}\r\n❯ {echoed_lines}\r\n{rule}".encode())
            if "\x1b[" in echoed_lines:
                assert tui.input_text(screen.text()) == prompt
        return screen.text()

    def read() -> list[dict[str, object]]:
        if not sent:
            return []
        if tick >= round(sent[-1] * 100) + 20:
            return [
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}},
                {"type": "system", "subtype": "turn_duration"},
            ]
        return [{"type": "user", "message": {"content": prompt}}]

    monkeypatch.setattr(transcript, "read", read)
    terminal = _fake_terminal(screen, outgoing=outgoing, poll=poll)
    tui.await_turn(terminal, turn, transcript, tmp_path, prompt)
    assert turn.done and turn.user_seen and turn.error is None
    assert sent == [expected_submit]


def test_delivery_does_not_submit_on_control_only_redraw_of_matching_placeholder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = "─" * 40
    tick = 0
    sent: list[float] = []
    outgoing = bytearray()
    turn = tui.Turn("sid")
    transcript = tui.Transcript("sid")
    screen = tui.Screen()
    screen.feed(f'{rule}\r\n❯ Try "work"\r\n{rule}'.encode())

    def ignore_answers(_answers: tui.Answers, _directory: Path, _turn: tui.Turn) -> None:
        pass

    monkeypatch.setattr(tui.time, "monotonic", lambda: tick / 100)
    monkeypatch.setattr(tui.Answers, "poll", ignore_answers)

    def poll() -> str:
        nonlocal tick
        tick += 5
        if tick >= 20 and outgoing.startswith(b"\x1b[200~"):
            outgoing.clear()
        if bytes(outgoing) == b"\r":
            sent.append((tick - 5) / 100)
            outgoing.clear()
        if tick == 25:
            screen.feed(b"\x1b[0m")
        if tick >= 120:
            turn.error = "stop-after-check"
        return screen.text()

    def no_rows() -> list[dict[str, object]]:
        return []

    monkeypatch.setattr(transcript, "read", no_rows)
    terminal = _fake_terminal(screen, outgoing=outgoing, poll=poll)
    tui.await_turn(terminal, turn, transcript, tmp_path, 'Try "work"')
    assert turn.error == "stop-after-check"
    assert sent == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PTY close path")
def test_terminal_close_does_not_double_close_master_on_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[int] = []
    killed = False

    def fake_close(fd: int) -> None:
        closed.append(fd)
        raise SystemExit(143)

    class _FakeProc:
        pid = 999999

        def poll(self) -> int | None:
            return None if not killed else 0

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            nonlocal killed
            killed = True

        def wait(self, timeout: float | None = None) -> int:
            return 0

    term = object.__new__(tui.Terminal)
    term.master = 777
    term.groups = set()
    term.process = cast(subprocess.Popen[bytes], _FakeProc())

    def no_groups(_root: int, *, session: int | None = None) -> set[int]:
        return set()

    def no_signal(_groups: set[int], _signum: int) -> None:
        pass

    monkeypatch.setattr("agentnave.claude_tui.terminal.spawned_groups", no_groups)
    monkeypatch.setattr("agentnave.claude_tui.terminal.signal_groups", no_signal)
    monkeypatch.setattr("agentnave.claude_tui.terminal.os.close", fake_close)
    with pytest.raises(SystemExit):
        term.close(turn_finished=True)
    assert closed == [777]
    assert killed is True


def test_clean_paste_busy_mode_guards_commands_and_preserves_zwj() -> None:
    zwj = "👨\u200d👩\u200d👧"
    assert tui.clean_paste("/compact", busy=True) == "[user message]\n/compact"
    assert tui.clean_paste("!ls", busy=True) == "[user message]\n!ls"
    assert tui.clean_paste("#memo", busy=True) == "[user message]\n#memo"
    assert tui.clean_paste("&bg", busy=True) == "[user message]\n&bg"
    assert tui.clean_paste("exit", busy=True) == "[user message]\nexit"
    assert tui.clean_paste("\u200b/clear", busy=True) == "[user message]\n\u200b/clear"
    assert tui.clean_paste("\u200bQUIT", busy=True) == "[user message]\n\u200bQUIT"
    assert tui.clean_paste(f"/note {zwj}", busy=True) == f"[user message]\n/note {zwj}"
    assert tui.clean_paste(f"plain {zwj}", busy=True) == f"plain {zwj}"
    assert tui.clean_paste("/compact", busy=False) == "\n/compact"


def test_turn_steer_c1_absorbed_mid_turn_dedupes_remove_and_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    turn = tui.Turn("sess-c1")
    turn.transcript({"type": "user", "message": {"role": "user", "content": "initial"}}, now=1.0)
    # Two identical mid-turn steers queued before absorption.
    turn.register_steer_sent("s1", "switch to CLAUDE_BETA", now=2.0)
    turn.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "switch to CLAUDE_BETA"},
        now=2.2,
    )
    turn.register_steer_sent("s2", "switch to CLAUDE_BETA", now=2.5)
    turn.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "switch to CLAUDE_BETA"},
        now=2.7,
    )
    acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert [(a["steer_id"], a["status"], a["provider_ref"]) for a in acks] == [
        ("s1", "accepted", "queue_enqueue"),
        ("s2", "accepted", "queue_enqueue"),
    ]

    # Claude emits both queue-operation(remove) and attachment(queued_command) with the same
    # delivery id for s1; that must pop only ONE queued entry, leaving s2 still pending.
    turn.transcript(
        {
            "type": "queue-operation",
            "operation": "remove",
            "reason": "absorbed_mid_turn",
            "content": "switch to CLAUDE_BETA",
            "deliveryId": "deliv-1",
        },
        now=4.0,
    )
    turn.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": "switch to CLAUDE_BETA",
                "delivery_id": "deliv-1",
            },
        },
        now=4.0,
    )
    turn.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "part1"}]},
        },
        now=5.0,
    )
    turn.hook({"hook_event_name": "Stop", "background_tasks": []}, now=5.1)
    turn.transcript({"type": "system", "subtype": "turn_duration"}, now=5.2)
    assert turn.done is False  # s2 is still queued

    # Now s2 runs via remove -> poll_timeout in same tick must NOT kill sub-turn #2 (R2).
    turn.transcript(
        {
            "type": "queue-operation",
            "operation": "remove",
            "reason": "absorbed_mid_turn",
            "content": "switch to CLAUDE_BETA",
            "deliveryId": "deliv-2",
        },
        now=6.0,
    )
    turn.poll_timeout(now=6.0)
    assert turn.done is False
    turn.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "CLAUDE_BETA"}]},
        },
        now=6.5,
    )
    turn.hook({"hook_event_name": "Stop", "background_tasks": []}, now=6.6)
    turn.transcript({"type": "system", "subtype": "turn_duration"}, now=6.7)
    assert turn.done is True
    assert turn.transcript_finished is True
    assert turn.reply_text() == "part1\n\nCLAUDE_BETA"


def test_turn_steer_c4_pure_text_dequeue_waits_for_followup_subturn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    turn = tui.Turn("sess-c4")
    turn.transcript(
        {"type": "user", "message": {"role": "user", "content": "write long text"}}, now=1.0
    )
    turn.register_steer_sent("s-c4", "reply TEXT_BETA_AFTER_QUEUE", now=2.0)
    turn.transcript(
        {
            "type": "queue-operation",
            "operation": "enqueue",
            "content": "reply TEXT_BETA_AFTER_QUEUE",
        },
        now=2.3,
    )
    assert turn.is_steer_confirmed("s-c4")

    # Pure-text sub-turn #1 ends with Stop #1 -> queue-operation(dequeue) -> turn_duration #1.
    turn.hook({"hook_event_name": "Stop", "background_tasks": []}, now=10.0)
    turn.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "TEXT_ALPHA"}]},
        },
        now=10.1,
    )
    turn.transcript({"type": "queue-operation", "operation": "dequeue"}, now=10.1)
    turn.transcript({"type": "system", "subtype": "turn_duration"}, now=10.1)
    assert turn.done is False
    assert turn.background_state_event()["waiting"] is False

    # Dequeued user sub-turn #2 runs and finishes.
    turn.transcript(
        {
            "type": "user",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "reply TEXT_BETA_AFTER_QUEUE"},
        },
        now=10.2,
    )
    turn.hook({"hook_event_name": "Stop", "background_tasks": []}, now=11.0)
    turn.transcript(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "TEXT_BETA_AFTER_QUEUE"}],
            },
        },
        now=11.1,
    )
    turn.transcript({"type": "system", "subtype": "turn_duration"}, now=11.1)
    assert turn.done is True
    assert turn.transcript_finished is True
    assert turn.reply_text() == "TEXT_ALPHA\n\nTEXT_BETA_AFTER_QUEUE"
    acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert len(acks) == 1 and acks[0]["provider_ref"] == "queue_enqueue"


def test_turn_steer_c3_background_wait_and_task_notification_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    turn = tui.Turn("sess-c3")
    turn.transcript({"type": "user", "message": {"role": "user", "content": "start bg"}}, now=1.0)
    turn.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "bg started"}]},
        },
        now=2.0,
    )
    turn.hook(
        {
            "hook_event_name": "Stop",
            "background_tasks": [{"id": "b1", "type": "shell", "status": "running"}],
        },
        now=2.1,
    )
    turn.transcript({"type": "system", "subtype": "turn_duration"}, now=2.2)
    assert turn.done is False
    assert turn.background_state_event()["only_background"] is True

    # Register an in-flight steer; a <task-notification> enqueue MUST NOT falsely ACK it.
    turn.register_steer_sent("s-c3", "[user message]\n/note reply CLAUDE_BG_BETA", now=3.0)
    assert turn.background_state_event(now=3.0)["only_background"] is False
    turn.transcript(
        {
            "type": "queue-operation",
            "operation": "enqueue",
            "content": "<task-notification><task-id>other</task-id></task-notification>",
        },
        now=3.1,
    )
    assert not turn.is_steer_confirmed("s-c3")

    # Paused background steer arrives directly as a human user row -> subturn_user ACK.
    turn.transcript(
        {
            "type": "user",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "[user message]\n/note reply CLAUDE_BG_BETA"},
        },
        now=3.3,
    )
    assert turn.is_steer_confirmed("s-c3")
    acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert [(a["steer_id"], a["status"], a["provider_ref"]) for a in acks] == [
        ("s-c3", "accepted", "subturn_user")
    ]
    assert turn.background_state_event()["only_background"] is False

    # Steer sub-turn finishes while b1 is still running -> keep waiting.
    turn.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "noted"}]},
        },
        now=4.0,
    )
    turn.hook(
        {
            "hook_event_name": "Stop",
            "background_tasks": [{"id": "b1", "type": "shell", "status": "running"}],
        },
        now=4.1,
    )
    turn.transcript({"type": "system", "subtype": "turn_duration"}, now=4.2)
    assert turn.done is False
    assert turn.background_state_event()["only_background"] is True

    # Background task finishes -> final Stop settles the turn.
    turn.transcript(
        {
            "type": "user",
            "turnOrigin": "task_notification",
            "message": {
                "role": "user",
                "content": "<task-notification><task-id>b1</task-id><status>completed</status></task-notification>",
            },
        },
        now=6.0,
    )
    turn.transcript(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "CLAUDE_BG_BETA"}],
            },
        },
        now=6.5,
    )
    turn.hook({"hook_event_name": "Stop", "background_tasks": []}, now=6.6)
    turn.transcript({"type": "system", "subtype": "turn_duration"}, now=6.7)
    assert turn.done is True
    assert "CLAUDE_BG_BETA" in turn.reply_text()


def test_turn_steer_c2_deferred_end_grace_confirm_and_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    # Branch A: steer pasted right as Stop #1 + turn_duration #1 land; user row arrives 0.3s later.
    turn_a = tui.Turn("sess-c2a")
    turn_a.transcript({"type": "user", "message": {"role": "user", "content": "first"}}, now=1.0)
    turn_a.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
        },
        now=9.9,
    )
    turn_a.register_steer_sent("s-c2a", "late steer", now=10.0)
    turn_a.hook({"hook_event_name": "Stop", "background_tasks": []}, now=10.05)
    turn_a.transcript({"type": "system", "subtype": "turn_duration"}, now=10.1)
    assert turn_a.done is False
    turn_a.transcript(
        {
            "type": "user",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "late steer"},
        },
        now=10.3,
    )
    assert turn_a.is_steer_confirmed("s-c2a")
    turn_a.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r2"}]},
        },
        now=11.0,
    )
    turn_a.hook({"hook_event_name": "Stop", "background_tasks": []}, now=11.1)
    turn_a.transcript({"type": "system", "subtype": "turn_duration"}, now=11.1)
    assert turn_a.done is True
    assert turn_a.reply_text() == "r1\n\nr2"

    # Branch B: paste never reaches transcript -> STEER_END_GRACE expires and turn finishes without
    # fabricating a rejected ACK.
    emitted.clear()
    turn_b = tui.Turn("sess-c2b")
    turn_b.transcript({"type": "user", "message": {"role": "user", "content": "first"}}, now=1.0)
    turn_b.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
        },
        now=9.9,
    )
    turn_b.register_steer_sent("s-c2b", "dropped steer", now=10.0)
    turn_b.hook({"hook_event_name": "Stop", "background_tasks": []}, now=10.05)
    turn_b.transcript({"type": "system", "subtype": "turn_duration"}, now=10.1)
    assert turn_b.done is False
    turn_b.poll_timeout(now=12.0)
    assert turn_b.done is False
    turn_b.poll_timeout(now=10.1 + tui.STEER_END_GRACE)
    assert turn_b.done is True
    assert turn_b.transcript_finished is True
    assert not any(e.get("type") == "agentnave_steer_ack" for e in emitted)


def test_await_ready_and_await_turn_reject_steers_during_startup_dialogs_and_empty_paste(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)
    monkeypatch.setattr("agentnave.claude_tui.emit", emitted.append)

    # 1) Startup rejects steers immediately without writing to PTY.
    def _ignore_poll(_self: tui.Answers, _directory: Path | None, _turn: tui.Turn) -> None:
        return None

    def _ignore_hooks(_directory: Path, _turn: tui.Turn, _now: float | None = None) -> None:
        return None

    answers = tui.Answers()
    answers.steers.append(("s-startup", "too early"))
    monkeypatch.setattr(tui.Answers, "poll", _ignore_poll)
    ready_screen = tui.Screen()
    ready_screen.feed(b"\xe2\x9d\xaf\n")
    outgoing = bytearray()
    tick = 0
    monkeypatch.setattr(tui.time, "monotonic", lambda: tick / 100)

    def poll_ready() -> str:
        nonlocal tick
        tick += 20
        return ready_screen.text()

    terminal = _fake_terminal(ready_screen, outgoing=outgoing, poll=poll_ready)
    turn = tui.Turn("sess-mutex")
    assert tui.await_ready(terminal, turn, answers) is True
    assert outgoing == bytearray()
    startup_acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert len(startup_acks) == 1 and startup_acks[0]["status"] == "rejected"
    assert startup_acks[0]["steer_id"] == "s-startup"

    # 2) Mid-turn: reject before user_seen, during pending_prompts, during dialog_open, and for
    # zero-width-only empty steers — never writing steer bytes to PTY.
    emitted.clear()
    outgoing.clear()
    transcript = tui.Transcript("sess-mutex")
    rows_queue: list[list[dict[str, object]]] = []
    monkeypatch.setattr(transcript, "read", lambda: rows_queue.pop(0) if rows_queue else [])
    monkeypatch.setattr("agentnave.claude_tui.read_hooks", _ignore_hooks)
    step = 0
    screen_text = "❯"
    pasted_bytes: list[bytes] = []

    def poll_turn() -> str:
        nonlocal step, tick, screen_text
        step += 1
        tick += 10
        if outgoing:
            pasted_bytes.append(bytes(outgoing))
            outgoing.clear()
        if step == 1:
            answers.steers.append(("s-before-user", "wait for initial"))
        elif step == 2:
            rows_queue.append([{"type": "user", "message": {"role": "user", "content": "init"}}])
        elif step == 3:
            turn.pending_prompts.add("p-1")
            answers.steers.append(("s-hook-prompt", "blocked by hook"))
        elif step == 4:
            turn.pending_prompts.clear()
            screen_text = "─" * 30 + "\n❯ 1. Yes\n2. No\nEnter to confirm"
            answers.steers.append(("s-dialog", "blocked by menu"))
        elif step == 5:
            screen_text = "❯"
            answers.steers.append(("s-empty", "\u200b   \u200d"))
        elif step >= 6:
            turn.error = "done-checking"
        return screen_text

    terminal_turn = _fake_terminal(ready_screen, outgoing=outgoing, poll=poll_turn)
    tui.await_turn(terminal_turn, turn, transcript, tmp_path, "init", answers)
    acks = {
        str(e["steer_id"]): (e["status"], str(e["reason"]))
        for e in emitted
        if e.get("type") == "agentnave_steer_ack"
    }
    assert acks["s-before-user"][0] == "rejected"
    assert acks["s-hook-prompt"][0] == "rejected"
    assert acks["s-dialog"][0] == "rejected"
    assert acks["s-empty"][0] == "rejected"
    # Only the initial prompt paste touched PTY; none of the 4 rejected steers were written.
    assert len(pasted_bytes) == 1 and b"init" in pasted_bytes[0]


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY runtime")
@pytest.mark.asyncio
async def test_fake_claude_live_steer_end_to_end_through_invocation_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real InvocationManager + ClaudeAdapter + standalone claude_tui helper + fake claude PTY."""
    from agentnave.core import InvocationManager

    fake_script = tmp_path / "claude"
    fake_script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, select, subprocess, sys, termios, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "sid = args[args.index('--session-id') + 1]\n"
        "settings = json.loads(Path(args[args.index('--settings') + 1]).read_text(encoding='utf-8'))\n"
        "stop_cmd = settings['hooks']['Stop'][0]['hooks'][0]\n"
        "transcript = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects/p' / f'{sid}.jsonl'\n"
        "transcript.parent.mkdir(parents=True, exist_ok=True)\n"
        "def write_row(obj):\n"
        "    with transcript.open('a', encoding='utf-8') as f:\n"
        "        f.write(json.dumps(obj, ensure_ascii=False) + '\\n')\n"
        "def fire_stop():\n"
        "    subprocess.run([stop_cmd['command'], *stop_cmd['args']],\n"
        "        input=json.dumps({'hook_event_name': 'Stop', 'background_tasks': []}).encode(),\n"
        "        check=True)\n"
        "fd = sys.stdin.fileno()\n"
        "attrs = termios.tcgetattr(fd)\n"
        "attrs[0] &= ~termios.ICRNL\n"
        "attrs[3] &= ~(termios.ICANON | termios.ECHO)\n"
        "termios.tcsetattr(fd, termios.TCSANOW, attrs)\n"
        "sys.stdout.write('─' * 30 + '\\n❯ \\n' + '─' * 30 + '\\n')\n"
        "sys.stdout.flush()\n"
        "buf = b''\n"
        "def read_pasted_submit():\n"
        "    global buf\n"
        "    while True:\n"
        "        r, _, _ = select.select([fd], [], [], 0.05)\n"
        "        if r:\n"
        "            chunk = os.read(fd, 4096)\n"
        "            if not chunk: break\n"
        "            buf += chunk\n"
        "            if b'\\x1b[200~' in buf and b'\\x1b[201~' in buf:\n"
        "                s = buf.index(b'\\x1b[200~') + 6\n"
        "                e = buf.index(b'\\x1b[201~')\n"
        "                text = buf[s:e].decode('utf-8')\n"
        "                sys.stdout.write('\\x1b[2J\\x1b[H' + '─' * 30 + '\\n❯ ' + text + '\\n' + '─' * 30 + '\\n')\n"
        "                sys.stdout.flush()\n"
        "                if b'\\r' in buf[e + 6:]:\n"
        "                    buf = buf[e + 6:].split(b'\\r', 1)[1]\n"
        "                    return text\n"
        "initial = read_pasted_submit()\n"
        "write_row({'type': 'user', 'turnOrigin': 'human', 'message': {'role': 'user', 'content': initial}})\n"
        "write_row({'type': 'assistant', 'message': {'role': 'assistant', 'model': 'fake-haiku', 'content': [{'type': 'text', 'text': 'TEXT_ALPHA'}]}})\n"
        "steered = read_pasted_submit()\n"
        "write_row({'type': 'queue-operation', 'operation': 'enqueue', 'content': steered})\n"
        "fire_stop()\n"
        "write_row({'type': 'queue-operation', 'operation': 'dequeue'})\n"
        "write_row({'type': 'system', 'subtype': 'turn_duration', 'durationMs': 100})\n"
        "write_row({'type': 'user', 'turnOrigin': 'human', 'message': {'role': 'user', 'content': steered}})\n"
        "write_row({'type': 'assistant', 'message': {'role': 'assistant', 'model': 'fake-haiku', 'content': [{'type': 'text', 'text': 'CLAUDE_BETA:' + steered}]}})\n"
        "fire_stop()\n"
        "write_row({'type': 'system', 'subtype': 'turn_duration', 'durationMs': 50})\n"
        "time.sleep(0.5)\n",
        encoding="utf-8",
    )
    fake_script.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    adapter = ClaudeAdapter()
    monkeypatch.setattr(adapter, "executable_path", lambda: str(fake_script))

    def _get_adapter(_name: str) -> ClaudeAdapter:
        return adapter

    monkeypatch.setattr("agentnave.core.get_adapter", _get_adapter)

    manager = InvocationManager()
    try:
        inv_id = manager.start(
            InvocationRequest(provider="claude", prompt="start work", cwd=tmp_path)
        )
        assert manager.supports_steer(inv_id) is True
        # Wait until initial user/assistant event arrives so user_seen is True.
        for _ in range(200):
            snap = manager.snapshot(inv_id)
            if snap.last_activity and snap.last_activity.kind == "message":
                break
            await asyncio.sleep(0.05)

        entry = await manager.steer(inv_id, "/note switch to beta", timeout=5.0)
        assert entry["delivery_status"] == "delivered_to_runtime"
        assert entry["provider_ref"] == "queue_enqueue"

        result = await manager.wait(inv_id, timeout_seconds=15)
        assert result is not None
        assert result.status == InvocationStatus.SUCCEEDED, result.error
        assert "TEXT_ALPHA" in result.output
        assert "CLAUDE_BETA:[user message]\n/note switch to beta" in result.output
    finally:
        await manager.shutdown()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PTY dialog mutex path")
def test_terminal_poll_write_false_does_not_flush_enter_into_dialog_and_pause_resets_timer() -> (
    None
):
    """V-F1: poll(write=False) reads a freshly drawn menu without flushing outgoing \\r,
    and on_dialog_pause cancels pending/retry Enter so a stale timer never blind-submits."""
    assert sys.platform != "win32"
    import select

    master, slave = os.openpty()
    try:
        os.set_blocking(master, False)
        os.set_blocking(slave, False)
        term = object.__new__(tui.Terminal)
        term.master = master
        term.screen = tui.Screen()
        term.outgoing = bytearray(b"\r")
        term._cursor_replies = bytearray()  # pyright: ignore[reportPrivateUsage]
        term.groups = set()
        term.groups_at = time.monotonic()
        term.process = cast(subprocess.Popen[bytes], SimpleNamespace(pid=os.getpid()))

        os.write(slave, ("─" * 30 + "\n❯ 1. Yes\n2. No\nEnter to confirm\n").encode("utf-8"))
        screen = term.poll(write=False)
        assert tui.dialog_open(screen) is True
        # Zero bytes were flushed to the PTY slave while reading the permission menu.
        assert select.select([slave], [], [], 0.05)[0] == []
        assert bytes(term.outgoing) == b"\r"

        sender = tui._SteerSender(  # pyright: ignore[reportPrivateUsage]
            steer_id="s-1", payload_len=10, pasted_at=1.0, submitted_at=None
        )
        sender.on_dialog_pause(term, tui.Turn("s"))
        assert term.outgoing == bytearray()
        assert sender.steer_id is None
        # After a 10s dialog pause ends, stepping the sender must NOT blind-emit b"\r".
        sender.step(term, tui.Turn("s"), tui.Answers(), now=15.0)
        assert term.outgoing == bytearray()
    finally:
        os.close(master)
        os.close(slave)


def test_turn_steer_interleaved_stop_duration_does_not_kill_subturn_two(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V-F2: C4 & C2 interleaved Stop/turn_duration from sub-turn #1 must never finish sub-turn #2."""
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    # C4 interleaved: Duration #1 -> user(steer) -> late Stop #1 -> Stop #2 + Duration #2.
    t4 = tui.Turn("sess-c4-interleave")
    t4.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "q1"},
        },
        now=1.0,
    )
    t4.register_steer_sent("s-c4", "follow up", now=2.0)
    t4.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "follow up"}, now=2.2
    )
    t4.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "ALPHA"}]},
        },
        now=5.0,
    )
    t4.transcript({"type": "queue-operation", "operation": "dequeue"}, now=5.1)
    t4.transcript(
        {"type": "system", "subtype": "turn_duration", "parentUuid": "a1"},
        now=5.1,
    )
    t4.transcript(
        {
            "type": "user",
            "uuid": "u2",
            "promptId": "p2",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "follow up"},
        },
        now=5.12,
    )
    # Late Stop #1 arrives AFTER user(steer) consumed _queued_steers.
    t4.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, now=5.2)
    assert t4.done is False

    t4.transcript(
        {
            "type": "assistant",
            "uuid": "a2",
            "parentUuid": "u2",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "BETA"}]},
        },
        now=6.0,
    )
    t4.hook({"hook_event_name": "Stop", "prompt_id": "p2", "background_tasks": []}, now=6.1)
    t4.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a2"}, now=6.1)
    assert t4.done is True
    assert t4.reply_text() == "ALPHA\n\nBETA"

    # C2 interleaved: Stop #1 -> user(late steer) -> Duration #1 -> Stop #2 + Duration #2.
    t2 = tui.Turn("sess-c2-interleave")
    t2.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "q1"},
        },
        now=1.0,
    )
    t2.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "FIRST"}]},
        },
        now=4.9,
    )
    t2.register_steer_sent("s-c2", "late steer", now=5.0)
    t2.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, now=5.05)
    t2.transcript(
        {
            "type": "user",
            "uuid": "u2",
            "promptId": "p2",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "late steer"},
        },
        now=5.1,
    )
    t2.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a1"}, now=5.15)
    assert t2.done is False
    t2.transcript(
        {
            "type": "assistant",
            "uuid": "a2",
            "parentUuid": "u2",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "LATE_OK"}]},
        },
        now=6.0,
    )
    t2.hook({"hook_event_name": "Stop", "prompt_id": "p2", "background_tasks": []}, now=6.1)
    t2.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a2"}, now=6.1)
    assert t2.done is True
    assert t2.reply_text() == "FIRST\n\nLATE_OK"


def test_turn_steer_queued_liveness_timeout_popall_and_no_delivery_id_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V-F3: queued steers cannot hang forever, popAll/empty remove clear queue, and missing
    deliveryId does not double-pop identical queued steers."""
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    # 1) Queued steer never starts -> QUEUED_STEER_GRACE expires with warning and finishes cleanly.
    t_hang = tui.Turn("sess-hang")
    t_hang.transcript({"type": "user", "message": {"role": "user", "content": "q1"}}, now=1.0)
    t_hang.register_steer_sent("s1", "never consumed", now=2.0)
    t_hang.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "never consumed"}, now=2.2
    )
    t_hang.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
        },
        now=5.0,
    )
    t_hang.hook({"hook_event_name": "Stop", "background_tasks": []}, now=5.1)
    t_hang.transcript({"type": "system", "subtype": "turn_duration"}, now=5.1)
    assert t_hang.done is False
    t_hang.poll_timeout(now=5.1 + tui.QUEUED_STEER_GRACE - 0.5)
    assert t_hang.done is False
    t_hang.poll_timeout(now=5.1 + tui.QUEUED_STEER_GRACE)
    assert t_hang.done is True
    assert any("did not start a follow-up sub-turn" in w for w in t_hang.warnings)

    # 2) popAll clears queued steers and finishes after STEER_END_GRACE without false timeout warning.
    t_pop = tui.Turn("sess-pop")
    t_pop.transcript({"type": "user", "message": {"role": "user", "content": "q1"}}, now=1.0)
    t_pop.register_steer_sent("s1", "drop me", now=2.0)
    t_pop.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "drop me"}, now=2.2
    )
    t_pop.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
        },
        now=4.0,
    )
    t_pop.hook({"hook_event_name": "Stop", "background_tasks": []}, now=4.1)
    t_pop.transcript({"type": "system", "subtype": "turn_duration"}, now=4.1)
    assert t_pop.done is False
    t_pop.transcript({"type": "queue-operation", "operation": "popAll"}, now=4.2)
    t_pop.poll_timeout(now=4.2)
    assert t_pop.done is False  # short grace in case Claude emits a continuation row
    t_pop.poll_timeout(now=4.2 + tui.STEER_END_GRACE)
    assert t_pop.done is True
    assert not t_pop.warnings

    # 3) Two identical steers with NO deliveryId: remove + queued_command only pops ONE.
    t_dup = tui.Turn("sess-dup")
    t_dup.transcript({"type": "user", "message": {"role": "user", "content": "q1"}}, now=1.0)
    for sid in ("d1", "d2"):
        t_dup.register_steer_sent(sid, "same text", now=2.0)
        t_dup.transcript(
            {"type": "queue-operation", "operation": "enqueue", "content": "same text"}, now=2.1
        )
    t_dup.transcript(
        {"type": "queue-operation", "operation": "remove", "content": "same text"}, now=3.0
    )
    t_dup.transcript(
        {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "same text"}},
        now=3.01,
    )
    t_dup.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
        },
        now=4.0,
    )
    t_dup.hook({"hook_event_name": "Stop", "background_tasks": []}, now=4.1)
    t_dup.transcript({"type": "system", "subtype": "turn_duration"}, now=4.1)
    assert t_dup.done is False  # second identical steer is still queued
    t_dup.transcript({"type": "queue-operation", "operation": "remove", "content": ""}, now=4.2)
    t_dup.poll_timeout(now=4.2 + tui.STEER_END_GRACE)
    assert t_dup.done is True


def test_turn_steer_stale_unconfirmed_does_not_hijack_retry_or_lock_only_background(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V-F4 & M-F1: stale unconfirmed steer recovers only_background after grace and never hijacks
    a fresh retry with identical text."""
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    turn = tui.Turn("sess-retry")
    turn.transcript({"type": "user", "message": {"role": "user", "content": "bg"}}, now=1.0)
    turn.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "started"}]},
        },
        now=1.5,
    )
    turn.hook(
        {
            "hook_event_name": "Stop",
            "background_tasks": [{"id": "b1", "type": "shell", "status": "running"}],
        },
        now=1.6,
    )
    turn.transcript({"type": "system", "subtype": "turn_duration"}, now=1.7)
    turn.register_steer_sent("s-lost", "same retry text", now=2.0)
    assert turn.background_state_event(now=2.5)["only_background"] is False
    # After STEER_END_GRACE elapses without confirmation, only_background recovers to True.
    assert (
        turn.background_state_event(now=2.0 + tui.STEER_END_GRACE + 0.1)["only_background"] is True
    )

    # Boss retries with the exact same text -> newest-first matching confirms s-retry, not s-lost.
    turn.register_steer_sent("s-retry", "same retry text", now=7.0)
    turn.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "same retry text"},
        now=7.2,
    )
    acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert len(acks) == 1 and acks[0]["steer_id"] == "s-retry"
    assert turn.is_steer_confirmed("s-retry") is True


def test_answers_drain_and_reject_and_task_notification_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V-F5, V-S1, M-Low: drain_and_reject drains multi-chunk stdin before rejecting; system
    <task-notification> enqueue is explicitly filtered."""
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    # 1) Multi-frame + >64KiB drain_and_reject across multiple read chunks (cross-platform).
    big_msg = "A" * 70000
    payload = (
        json.dumps({"type": "agentnave_steer", "steer_id": "s-big", "message": big_msg})
        + "\n"
        + json.dumps({"type": "agentnave_steer", "steer_id": "s-tail", "message": "tail"})
        + "\n"
    ).encode("utf-8")
    stream = bytearray(payload)

    def _pipe_ready() -> bool:
        return bool(stream)

    def _read_pipe(_fd: int, n: int) -> bytes:
        chunk = bytes(stream[:n])
        del stream[:n]
        return chunk

    monkeypatch.setattr("agentnave.claude_tui.hooks._input_ready", _pipe_ready)
    monkeypatch.setattr("agentnave.claude_tui.hooks.os.read", _read_pipe)
    answers = tui.Answers()
    turn = tui.Turn("sess-drain")
    answers.drain_and_reject(turn, "Current turn has already ended")
    acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert [(a["steer_id"], a["status"]) for a in acks] == [
        ("s-big", "rejected"),
        ("s-tail", "rejected"),
    ]

    # 2) V-S1: queue-operation(enqueue) carrying <task-notification> is explicitly skipped even
    # if an unconfirmed steer somehow shares the same text; human user row with turnOrigin=human
    # is NOT misclassified as a task notification.
    emitted.clear()
    t_notif = tui.Turn("sess-notif")
    t_notif.transcript({"type": "user", "message": {"role": "user", "content": "init"}}, now=1.0)
    t_notif.register_steer_sent("s-notif", "<task-notification>hi</task-notification>", now=2.0)
    t_notif.transcript(
        {
            "type": "queue-operation",
            "operation": "enqueue",
            "content": "<task-notification>hi</task-notification>",
        },
        now=2.1,
    )
    assert not t_notif.is_steer_confirmed("s-notif")
    t_notif.transcript(
        {
            "type": "user",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "<task-notification>hi</task-notification>"},
        },
        now=2.2,
    )
    assert t_notif.is_steer_confirmed("s-notif")


def test_round2_state_machine_regressions_r1_r3_r5_r6_and_tool_result_subturn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover PR #617 Round 2 findings: R1 (deferred->queued hold handoff), R3 (stale s-lost
    not falsely ACKed on s-retry dequeue), R5 (PAIR_TIMEOUT + late other half), R6 (remove
    does not mask user dequeue), and R2-F1 (tool_result + text does not inflate _active_subturns)."""
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    # R1: enqueue arriving during unconfirmed hold upgrades to queued grace instead of hanging.
    t1 = tui.Turn("sess-r1")
    t1.transcript({"type": "user", "message": {"role": "user", "content": "q1"}}, now=1.0)
    t1.transcript(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "a1"}]},
        },
        now=9.8,
    )
    t1.register_steer_sent("s1", "late enqueue", now=9.9)
    t1.hook({"hook_event_name": "Stop", "background_tasks": []}, now=10.0)
    t1.transcript({"type": "system", "subtype": "turn_duration"}, now=10.0)
    assert t1.done is False
    t1.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "late enqueue"},
        now=10.2,
    )
    t1.poll_timeout(now=15.0)
    assert t1.done is False
    t1.poll_timeout(now=10.2 + tui.QUEUED_STEER_GRACE)
    assert t1.done is True
    assert any("did not start a follow-up sub-turn" in w for w in t1.warnings)

    # R3: s-lost timed out -> s-retry enqueued -> s-retry dequeues user row: s-lost gets NO fake ACK
    # and _queued_steers is cleanly consumed (no 8s hang).
    emitted.clear()
    t3 = tui.Turn("sess-r3")
    t3.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "q1"},
        },
        now=1.0,
    )
    t3.register_steer_sent("s-lost", "same retry text", now=2.0)
    t3.register_steer_sent("s-retry", "same retry text", now=7.0)
    t3.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "same retry text"},
        now=7.2,
    )
    t3.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
        },
        now=9.0,
    )
    t3.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, now=9.1)
    t3.transcript({"type": "queue-operation", "operation": "dequeue"}, now=9.1)
    t3.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a1"}, now=9.1)
    t3.transcript(
        {
            "type": "user",
            "uuid": "u2",
            "promptId": "p2",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "same retry text"},
        },
        now=9.3,
    )
    t3.transcript(
        {
            "type": "assistant",
            "uuid": "a2",
            "parentUuid": "u2",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r2"}]},
        },
        now=10.0,
    )
    t3.hook({"hook_event_name": "Stop", "prompt_id": "p2", "background_tasks": []}, now=10.1)
    t3.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a2"}, now=10.1)
    assert t3.done is True
    assert not t3.warnings
    acks3 = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert [(a["steer_id"], a["provider_ref"]) for a in acks3] == [("s-retry", "queue_enqueue")]

    # R5: PAIR_TIMEOUT settles p1, then late Stop(p1) arrives while p2 runs -> must NOT kill p2.
    t5 = tui.Turn("sess-r5")
    t5.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "q1"},
        },
        now=1.0,
    )
    t5.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
        },
        now=4.9,
    )
    t5.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a1"}, now=5.0)
    t5.transcript(
        {
            "type": "user",
            "uuid": "u2",
            "promptId": "p2",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "steer"},
        },
        now=5.1,
    )
    t5.poll_timeout(now=9.0)  # Duration(p1) times out -> p1 settled, p2 still running
    assert t5.done is False
    t5.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, now=9.5)
    t5.poll_timeout(now=15.0)  # late Stop(p1) was ignored, p2 still alive
    assert t5.done is False
    t5.transcript(
        {
            "type": "assistant",
            "uuid": "a2",
            "parentUuid": "u2",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r2"}]},
        },
        now=16.0,
    )
    t5.hook({"hook_event_name": "Stop", "prompt_id": "p2", "background_tasks": []}, now=16.1)
    t5.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a2"}, now=16.1)
    assert t5.done is True
    assert t5.reply_text() == "r1\n\nr2"

    # R6: remove(s1) without attachment does NOT mask user(s2) within 1s.
    t6 = tui.Turn("sess-r6")
    t6.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "q1"},
        },
        now=1.0,
    )
    for sid in ("g1", "g2"):
        t6.register_steer_sent(sid, "go", now=2.0)
        t6.transcript({"type": "queue-operation", "operation": "enqueue", "content": "go"}, now=2.1)
    t6.transcript({"type": "queue-operation", "operation": "remove", "content": "go"}, now=3.0)
    t6.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r1"}]},
        },
        now=3.2,
    )
    t6.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, now=3.3)
    t6.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a1"}, now=3.3)
    t6.transcript(
        {
            "type": "user",
            "uuid": "u2",
            "promptId": "p2",
            "turnOrigin": "human",
            "message": {"role": "user", "content": "go"},
        },
        now=3.5,
    )
    t6.transcript(
        {
            "type": "assistant",
            "uuid": "a2",
            "parentUuid": "u2",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "r2"}]},
        },
        now=4.0,
    )
    t6.hook({"hook_event_name": "Stop", "prompt_id": "p2", "background_tasks": []}, now=4.1)
    t6.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a2"}, now=4.1)
    assert t6.done is True
    assert not t6.warnings

    # R2-F1: tool_result + accompanying text block (and duplicate promptId) do NOT inflate _active_subturns.
    t_tr = tui.Turn("sess-tool-text")
    t_tr.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "q1"},
        },
        now=1.0,
    )
    t_tr.transcript(
        {
            "type": "user",
            "uuid": "u1b",
            "promptId": "p1",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "ok"},
                    {"type": "text", "text": "hook note"},
                ],
            },
        },
        now=2.0,
    )
    t_tr.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
        },
        now=3.0,
    )
    t_tr.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, now=3.1)
    t_tr.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a1"}, now=3.1)
    assert t_tr.done is True


def test_round2_dialog_pause_unsent_paste_and_windows_writing_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover R4 / R2-F2: unsent paste cancels cleanly with rejected ACK; Windows in-flight
    _writing_kind='outgoing' protects outgoing from truncation by on_dialog_pause."""
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    # 1) Unsent paste blocked behind cursor replies cancels cleanly with rejected ACK.
    frame = b"\x1b[200~hello\x1b[201~"
    out_buf = bytearray(frame)

    def _has_out() -> bool:
        return bool(out_buf)

    def _no_enter() -> None:
        return None

    def _cancel_paste(exp: bytes) -> bool:
        if bytes(out_buf) == exp:
            out_buf.clear()
            return True
        return False

    term_unsent = SimpleNamespace(
        outgoing=out_buf,
        screen=tui.Screen(),
        has_pending_outgoing=_has_out,
        cancel_pending_enter=_no_enter,
        cancel_unsent_paste=_cancel_paste,
    )
    turn_u = tui.Turn("sess-unsent")
    turn_u.register_steer_sent("s-unsent", "hello", now=1.0)
    sender_u = tui._SteerSender(  # pyright: ignore[reportPrivateUsage]
        steer_id="s-unsent", paste_frame=frame, payload_len=5, pasted_at=None
    )
    sender_u.on_dialog_pause(cast(tui.Terminal, term_unsent), turn_u)
    assert out_buf == bytearray()
    assert sender_u.steer_id is None
    assert turn_u.is_steer_confirmed("s-unsent")
    acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert len(acks) == 1 and acks[0]["steer_id"] == "s-unsent" and acks[0]["status"] == "rejected"

    # 2) WindowsTerminal in-flight outgoing write: cancel_pending_enter must NOT clear outgoing
    # while _writing_kind == "outgoing", and has_pending_outgoing stays True until harvested.
    from agentnave.claude_tui.windows_terminal import WindowsTerminal

    win = object.__new__(WindowsTerminal)
    win.outgoing = bytearray(b"\r")
    win._cursor_replies = bytearray()  # pyright: ignore[reportPrivateUsage]
    win._writing = True  # pyright: ignore[reportPrivateUsage]
    win._writing_kind = "outgoing"  # pyright: ignore[reportPrivateUsage]
    win.cancel_pending_enter()
    assert bytes(win.outgoing) == b"\r"
    assert win.has_pending_outgoing() is True
    assert win.cancel_unsent_paste(b"\r") is False


def test_turn_steer_late_ack_after_long_tool_via_queued_command_and_pasted_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    # 1) Long tool execution (>60s, past old 30s retention): late absorption via attachment
    #    queued_command with list-typed prompt confirms s1; duplicate source_uuid must NOT
    #    falsely confirm s2; non-human origin and tool_result.content quote must NOT confirm.
    turn = tui.Turn("sess-long-tool")
    turn.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "run long suite"},
        },
        now=1.0,
    )
    turn.register_steer_sent("s1", "focus on tests/test_claude_tui.py", now=2.0)
    turn.poll_timeout(now=65.0)
    assert not turn.is_steer_confirmed("s1")

    # Tool output quoting the exact steer text must never falsely confirm s1.
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t-quote",
                        "content": "focus on tests/test_claude_tui.py",
                    }
                ],
            },
        },
        now=66.0,
    )
    assert not turn.is_steer_confirmed("s1")

    # Non-human queued_command (peer/task-notification) must never falsely confirm s1.
    turn.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": "focus on tests/test_claude_tui.py",
                "source_uuid": "peer-1",
                "origin": {"kind": "peer"},
            },
        },
        now=67.0,
    )
    assert not turn.is_steer_confirmed("s1")

    # Real human mid-turn absorption with list-typed prompt confirms s1 after 70s.
    turn.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": [{"type": "text", "text": "focus on tests/test_claude_tui.py"}],
                "source_uuid": "src-1",
                "humanTurn": True,
                "origin": {"kind": "human"},
            },
        },
        now=72.0,
    )
    assert turn.is_steer_confirmed("s1")

    # Duplicate queued_command with same source_uuid must NOT confirm a new steer with same text.
    turn.register_steer_sent("s2", "focus on tests/test_claude_tui.py", now=73.0)
    turn.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": "focus on tests/test_claude_tui.py",
                "source_uuid": "src-1",
                "humanTurn": True,
                "origin": {"kind": "human"},
            },
        },
        now=73.5,
    )
    assert not turn.is_steer_confirmed("s2")

    # Top-level text block alongside tool_result confirms s2 without inflating _active_subturns.
    turn.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t-1", "content": "done"},
                    {"type": "text", "text": "focus on tests/test_claude_tui.py"},
                ],
            },
        },
        now=74.0,
    )
    assert turn.is_steer_confirmed("s2")

    turn.transcript(
        {
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "all done"}]},
        },
        now=75.0,
    )
    turn.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, now=75.1)
    turn.transcript({"type": "system", "subtype": "turn_duration", "parentUuid": "a1"}, now=75.1)
    assert turn.done is True
    acks = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert [(a["steer_id"], a["status"], a["provider_ref"]) for a in acks] == [
        ("s1", "accepted", "queued_command"),
        ("s2", "accepted", "subturn_user"),
    ]

    # 2) <pasted_content> wrapper and data.content payload in queue-operation(enqueue) match cleanly.
    emitted.clear()
    t_paste = tui.Turn("sess-pasted")
    t_paste.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "q"},
        },
        now=1.0,
    )
    t_paste.register_steer_sent("s-paste", "line one\nline two", now=2.0)
    t_paste.transcript(
        {
            "type": "queue-operation",
            "operation": "enqueue",
            "data": {"content": "<pasted_content>\nline one\nline two\n</pasted_content>"},
        },
        now=2.3,
    )
    assert t_paste.is_steer_confirmed("s-paste")
    t_paste.transcript(
        {
            "type": "queue-operation",
            "operation": "remove",
            "content": "<pasted_content>line one\nline two</pasted_content>",
            "deliveryId": "deliv-paste",
        },
        now=3.0,
    )
    # Paired attachment for deliv-paste must not confirm another identical steer.
    t_paste.register_steer_sent("s-paste-2", "line one\nline two", now=3.05)
    t_paste.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": "<pasted_content>line one\nline two</pasted_content>",
                "delivery_id": "deliv-paste",
            },
        },
        now=3.1,
    )
    assert not t_paste.is_steer_confirmed("s-paste-2")
    acks_p = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert [(a["steer_id"], a["provider_ref"]) for a in acks_p] == [("s-paste", "queue_enqueue")]

    # 3) Review F-01 & low-severity regressions:
    #    - remove without deliveryId followed within 1s by paired queued_command WITH source_uuid
    #      must NOT confirm a second identical unconfirmed steer (and must record source_uuid).
    #    - string-typed non-human origin and humanTurn=False must NOT confirm steers.
    #    - tool_result with a real text block + whitespace-only text block must confirm only ONE
    #      steer when two identical steers are unconfirmed within 3s.
    emitted.clear()
    t_dedup = tui.Turn("sess-dedup-f01")
    t_dedup.transcript(
        {
            "type": "user",
            "uuid": "u1",
            "promptId": "p1",
            "message": {"role": "user", "content": "q"},
        },
        now=1.0,
    )
    t_dedup.register_steer_sent("f1", "check tests", now=2.0)
    t_dedup.transcript(
        {"type": "queue-operation", "operation": "enqueue", "content": "check tests"}, now=2.1
    )
    t_dedup.transcript(
        {"type": "queue-operation", "operation": "remove", "content": "check tests"}, now=3.0
    )
    t_dedup.register_steer_sent("f2", "check tests", now=3.1)
    t_dedup.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": "check tests",
                "source_uuid": "src-after-idless-remove",
                "humanTurn": True,
                "origin": {"kind": "human"},
            },
        },
        now=3.2,
    )
    assert not t_dedup.is_steer_confirmed("f2")
    # Repeat with same source_uuid also ignored.
    t_dedup.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": "check tests",
                "source_uuid": "src-after-idless-remove",
                "humanTurn": True,
                "origin": {"kind": "human"},
            },
        },
        now=5.0,
    )
    assert not t_dedup.is_steer_confirmed("f2")

    # String-typed non-human origin and explicit humanTurn=False must not confirm f2.
    t_dedup.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": "check tests",
                "source_uuid": "src-str-origin",
                "origin": "peer",
            },
        },
        now=5.1,
    )
    t_dedup.transcript(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "prompt": "check tests",
                "source_uuid": "src-nonhuman-flag",
                "humanTurn": False,
            },
        },
        now=5.2,
    )
    assert not t_dedup.is_steer_confirmed("f2")

    # Two identical fresh steers + one tool_result row with text + whitespace block -> only ONE confirmed.
    t_dedup.register_steer_sent("f3", "check tests", now=5.5)
    t_dedup.transcript(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t-dup", "content": "ok"},
                    {"type": "text", "text": "check tests"},
                    {"type": "text", "text": "   "},
                ],
            },
        },
        now=5.6,
    )
    assert t_dedup.is_steer_confirmed("f3")
    assert not t_dedup.is_steer_confirmed("f2")
    acks_f = [e for e in emitted if e.get("type") == "agentnave_steer_ack"]
    assert [(a["steer_id"], a["provider_ref"]) for a in acks_f] == [
        ("f1", "queue_enqueue"),
        ("f3", "subturn_user"),
    ]


def test_steer_sender_waits_for_multiline_echo_and_stops_retrying_once_input_clears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    rule = "─" * 40
    screen = tui.Screen()
    screen.feed(f"{rule}\r\n❯ \r\n{rule}\r\n? for shortcuts".encode())
    outgoing = bytearray()

    def _cancel_paste(exp: bytes) -> bool:
        if bytes(outgoing) == exp:
            outgoing.clear()
            return True
        return False

    term = cast(
        tui.Terminal,
        SimpleNamespace(
            outgoing=outgoing,
            screen=screen,
            has_pending_outgoing=lambda: bool(outgoing),
            cancel_pending_enter=lambda: outgoing.clear() if bytes(outgoing) == b"\r" else None,
            cancel_unsent_paste=_cancel_paste,
        ),
    )
    turn = tui.Turn("sess-sender", user_seen=True)
    answers = tui.Answers()
    answers.steers.append(("s-ml", "line one\nline two"))
    sender = tui._SteerSender()  # pyright: ignore[reportPrivateUsage]

    # Step 1: queues bracketed paste.
    sender.step(term, turn, answers, now=1.0)
    assert outgoing.startswith(b"\x1b[200~") and outgoing.endswith(b"\x1b[201~")
    outgoing.clear()  # PTY drained the paste.

    # Step 2: paste drained at t=1.05; Ink collapses it into a paste badge at t=1.20.
    sender.step(term, turn, answers, now=1.05)
    assert outgoing == bytearray()
    screen.feed(f"\x1b[2J\x1b[H{rule}\r\n❯ [Pasted text #1 +1 lines]\r\n{rule}".encode())
    sender.step(term, turn, answers, now=1.20)
    assert outgoing == bytearray()
    # Must wait until pasted_at + 0.50 (1.55), not blindly press Enter at +0.20 (1.25).
    sender.step(term, turn, answers, now=1.40)
    assert outgoing == bytearray()
    sender.step(term, turn, answers, now=1.56)
    assert bytes(outgoing) == b"\r"
    outgoing.clear()

    # If the badge is STILL in the box (Enter swallowed), retry at +1.0s.
    sender.step(term, turn, answers, now=2.57)
    assert bytes(outgoing) == b"\r"
    outgoing.clear()

    # Now Claude accepts the retry Enter and clears the input box; sender must NOT spam another
    # blind Enter, AND must NOT fabricate an accepted ACK without transcript confirmation.
    screen.feed(f"\x1b[2J\x1b[H{rule}\r\n❯ \r\n{rule}".encode())
    sender.step(term, turn, answers, now=3.80)
    assert outgoing == bytearray()
    assert not turn.is_steer_confirmed("s-ml")
    assert not emitted
    # After the 3.5s sender window expires, sender resets so subsequent steers are unblocked,
    # while turn still retains s-ml for late confirmation.
    sender.step(term, turn, answers, now=5.10)
    assert sender.steer_id is None
    assert not turn.is_steer_confirmed("s-ml")


def test_session_start_hook_emits_init_model_cleanly_and_ignores_invalid_or_foreign_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr("agentnave.claude_tui.turn.emit", emitted.append)

    settings = json.loads(tui.write_settings(tmp_path).read_text(encoding="utf-8"))
    assert "SessionStart" in settings["hooks"]

    # Real hook subprocess: must exit 0 with empty stdout (never inject text into Claude context)
    # and write only the expected metadata fields to event-*.json.
    payload = {
        "hook_event_name": "SessionStart",
        "session_id": "sess-init",
        "source": "startup",
        "model": "claude-sonnet-4-6",
        "permission_mode": "auto",
        "extra_secret": "do-not-write",
    }
    done = subprocess.run(
        [sys.executable, *tui.HELPER, "hook", str(tmp_path)],
        input=json.dumps(payload).encode("utf-8"),
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert done.stdout == b""
    [event_file] = tmp_path.glob("event-*.json")
    recorded = json.loads(event_file.read_text(encoding="utf-8"))
    assert recorded == {
        "hook_event_name": "SessionStart",
        "session_id": "sess-init",
        "source": "startup",
        "model": "claude-sonnet-4-6",
        "permission_mode": "auto",
    }

    # await_ready reads SessionStart hooks during startup and emits system/init with model.
    turn = tui.Turn("sess-init")
    screen = tui.Screen()
    screen.feed(b"\xe2\x9d\xaf\n")
    tick = 0
    monkeypatch.setattr(tui.time, "monotonic", lambda: tick / 100)

    def poll_ready() -> str:
        nonlocal tick
        tick += 20
        return screen.text()

    terminal = _fake_terminal(screen, poll=poll_ready)
    assert tui.await_ready(terminal, turn, None, tmp_path) is True
    assert emitted == [
        {
            "type": "system",
            "subtype": "init",
            "session_id": "sess-init",
            "model": "claude-sonnet-4-6",
        }
    ]
    assert ClaudeAdapter().event_model(emitted[0]) == "claude-sonnet-4-6"

    # Duplicate SessionStart with the same (session_id, model) is deduplicated.
    emitted.clear()
    turn.hook(recorded)
    assert emitted == []

    # Foreign session_id and invalid/placeholder models are ignored.
    turn2 = tui.Turn("sess-main")
    bad_events: tuple[dict[str, object], ...] = (
        {"hook_event_name": "SessionStart", "session_id": "other-session", "model": "claude-opus"},
        {"hook_event_name": "SessionStart", "session_id": "sess-main", "model": "unknown"},
        {"hook_event_name": "SessionStart", "session_id": "sess-main", "model": "<synthetic>"},
        {"hook_event_name": "SessionStart", "session_id": "sess-main", "model": "\nbad"},
        {"hook_event_name": "SessionStart", "session_id": "sess-main"},
    )
    for bad in bad_events:
        turn2.hook(bad)
    assert emitted == [] and turn2.model is None

    # After an assistant message has already been observed, SessionStart does not emit a late init.
    turn2.assistant = {"role": "assistant", "model": "claude-actual", "content": []}
    turn2.hook(
        {"hook_event_name": "SessionStart", "session_id": "sess-main", "model": "claude-late"}
    )
    assert emitted == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY runtime")
@pytest.mark.asyncio
async def test_fake_claude_session_start_model_and_late_steer_ack_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end: SessionStart reports model before first reply, and a steer absorbed via
    queued_command after the synchronous timeout updates delivery_unknown -> delivered_to_runtime."""
    from agentnave.core import InvocationManager

    ready_to_reply = tmp_path / "release-tool"
    fake_script = tmp_path / "claude"
    fake_script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, select, subprocess, sys, termios, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "sid = args[args.index('--session-id') + 1]\n"
        "settings = json.loads(Path(args[args.index('--settings') + 1]).read_text(encoding='utf-8'))\n"
        "def fire_hook(name, payload):\n"
        "    cmd = settings['hooks'][name][0]['hooks'][0]\n"
        "    res = subprocess.run([cmd['command'], *cmd['args']],\n"
        "        input=json.dumps({'hook_event_name': name, **payload}).encode(),\n"
        "        capture_output=True, check=True)\n"
        "    assert res.stdout == b'', res.stdout\n"
        "fire_hook('SessionStart', {'session_id': sid, 'source': 'startup', 'model': 'claude-live-init'})\n"
        "transcript = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects/p' / f'{sid}.jsonl'\n"
        "transcript.parent.mkdir(parents=True, exist_ok=True)\n"
        "def write_row(obj):\n"
        "    with transcript.open('a', encoding='utf-8') as f:\n"
        "        f.write(json.dumps(obj, ensure_ascii=False) + '\\n')\n"
        "fd = sys.stdin.fileno()\n"
        "attrs = termios.tcgetattr(fd)\n"
        "attrs[0] &= ~termios.ICRNL\n"
        "attrs[3] &= ~(termios.ICANON | termios.ECHO)\n"
        "termios.tcsetattr(fd, termios.TCSANOW, attrs)\n"
        "sys.stdout.write('─' * 30 + '\\n❯ \\n' + '─' * 30 + '\\n')\n"
        "sys.stdout.flush()\n"
        "buf = b''\n"
        "def read_pasted_submit():\n"
        "    global buf\n"
        "    while True:\n"
        "        r, _, _ = select.select([fd], [], [], 0.05)\n"
        "        if r:\n"
        "            chunk = os.read(fd, 4096)\n"
        "            if not chunk: break\n"
        "            buf += chunk\n"
        "            if b'\\x1b[200~' in buf and b'\\x1b[201~' in buf:\n"
        "                s = buf.index(b'\\x1b[200~') + 6\n"
        "                e = buf.index(b'\\x1b[201~')\n"
        "                text = buf[s:e].decode('utf-8')\n"
        "                sys.stdout.write('\\x1b[2J\\x1b[H' + '─' * 30 + '\\n❯ ' + text + '\\n' + '─' * 30 + '\\n')\n"
        "                sys.stdout.flush()\n"
        "                if b'\\r' in buf[e + 6:]:\n"
        "                    buf = buf[e + 6:].split(b'\\r', 1)[1]\n"
        "                    sys.stdout.write('\\x1b[2J\\x1b[H' + '─' * 30 + '\\n❯ \\n' + '─' * 30 + '\\n')\n"
        "                    sys.stdout.flush()\n"
        "                    return text\n"
        "initial = read_pasted_submit()\n"
        "write_row({'type': 'user', 'uuid': 'u1', 'promptId': 'p1', 'turnOrigin': 'human', 'message': {'role': 'user', 'content': initial}})\n"
        "# Emit a tool_use block without a model field to simulate a long-running Bash tool.\n"
        "write_row({'type': 'assistant', 'uuid': 'a0', 'parentUuid': 'u1', 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'tool-1', 'name': 'Bash', 'input': {'command': 'pytest'}}]}})\n"
        "steered = read_pasted_submit()\n"
        f"release = Path({str(ready_to_reply)!r})\n"
        "deadline = time.monotonic() + 15\n"
        "while not release.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.05)\n"
        "# Tool completes and absorbs the queued steer as an attachment (no queue-operation).\n"
        "write_row({'type': 'user', 'uuid': 'u1-res', 'parentUuid': 'a0', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'tool-1', 'content': 'ok'}]}})\n"
        "write_row({\n"
        "    'type': 'attachment',\n"
        "    'attachment': {\n"
        "        'type': 'queued_command',\n"
        "        'prompt': [{'type': 'text', 'text': steered}],\n"
        "        'source_uuid': 'late-src-1',\n"
        "        'humanTurn': True,\n"
        "        'origin': {'kind': 'human'},\n"
        "    },\n"
        "})\n"
        "write_row({'type': 'assistant', 'uuid': 'a1', 'parentUuid': 'u1-res', 'message': {'role': 'assistant', 'model': 'claude-live-init', 'content': [{'type': 'text', 'text': 'ABSORBED:' + steered}]}})\n"
        "fire_hook('Stop', {'prompt_id': 'p1', 'background_tasks': []})\n"
        "write_row({'type': 'system', 'subtype': 'turn_duration', 'parentUuid': 'a1'})\n"
        "time.sleep(0.5)\n",
        encoding="utf-8",
    )
    fake_script.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    adapter = ClaudeAdapter()
    monkeypatch.setattr(adapter, "executable_path", lambda: str(fake_script))

    def _get_adapter(_name: str) -> ClaudeAdapter:
        return adapter

    monkeypatch.setattr("agentnave.core.get_adapter", _get_adapter)

    late_acks: list[dict[str, object]] = []
    manager = InvocationManager()
    manager.on_late_steer_ack = lambda _inv_id, entry: late_acks.append(dict(entry))
    try:
        inv_id = manager.start(
            InvocationRequest(provider="claude", prompt="run long tool", cwd=tmp_path)
        )
        # Wait until the long Bash tool is active (user_seen=True, no assistant model emitted yet).
        for _ in range(200):
            snap = manager.snapshot(inv_id)
            if snap.last_activity is not None and snap.last_activity.kind == "tool":
                break
            await asyncio.sleep(0.05)
        assert manager.reported_model(inv_id) == "claude-live-init"

        # Short sync timeout simulates a long tool holding the queue past the 5s window.
        entry = await manager.steer(inv_id, "adjust plan after tool", timeout=0.9)
        assert entry["delivery_status"] == "delivery_unknown"

        # Release the long tool; Claude absorbs the steer and emits queued_command.
        ready_to_reply.write_text("go", encoding="utf-8")
        result = await manager.wait(inv_id, timeout_seconds=15)
        assert result is not None
        assert result.status == InvocationStatus.SUCCEEDED, result.error
        assert "ABSORBED:adjust plan after tool" in result.output
        assert entry["delivery_status"] == "delivered_to_runtime"
        assert entry["provider_ref"] == "queued_command"
        assert len(late_acks) == 1 and late_acks[0]["delivery_status"] == "delivered_to_runtime"
    finally:
        await manager.shutdown()


_LSP_DIALOG_BODY = (
    "  LSP plugin recommendation\n\n"
    "  LSP provides code intelligence like go-to-definition and error checking\n\n"
    "  Plugin: pyright-lsp\n"
    "  Marketplace: claude-plugins-official\n"
    "  Triggered by: .py files\n"
    "  Description: Python language server (Pyright) for type checking and code intelligence\n\n"
    "  Plugins can run code on your computer, with access to your files and shell.\n"
    "  Install this LSP plugin?\n"
    "  ❯ 1. Not now\n"
    "    2. Yes, install\n"
    "    3. Never for this plugin\n"
    "    4. Disable all LSP recommendations\n\n"
    "  enter to confirm · esc to cancel"
)


def _lsp_over_diff() -> tuple[bytes, bytes]:
    """Synthetic PTY replay. Only the flattened 600-character warning survived the incident."""
    tails = (
        "b.widths[0] - a.widths[0])[0]?.lines[0];",
        "1672 - const fill = (part, most) => { let cut = letters(part); while (cut.length > 1",
        '- && measure(`${cut.join("")}…`) > most) cut.pop(); return `${cut.join("").trimEnd',
        "-()}…`; };",
        "1674 + const fill = (part, most) => {",
        "1675 + const cut = letters(part);",
        '1676 + while (cut.length > 1 && measure(`${cut.join("")}…`) > most) cut.pop();',
        '1677 + const kept = cut.join(""), whole = inNumber(kept, part.slice(kept.length))',
    )
    # First draw a diff, then overwrite the left cells and erase the old right cells.
    # Omitting ECH reproduces the mixed rows, including the diff after the footer.
    body = _LSP_DIALOG_BODY.splitlines()
    first_row = len(body) + 2 - len(tails)  # One-based rows, below the rule.
    diff = "".join(f"\x1b[{i};81H{tail}" for i, tail in enumerate(tails, first_row))
    dialog = "\x1b[H" + "─" * 60 + "\r\n" + "\r\n".join(body)
    erase = "".join(f"\x1b[{i};81H\x1b[{len(tail)}X" for i, tail in enumerate(tails, first_row))
    return (diff + dialog).encode(), erase.encode()


def test_lsp_diff_tails_erased_across_pty_reads() -> None:
    screen = tui.Screen()
    mixed, erase = _lsp_over_diff()
    screen.feed(mixed)
    assert tui.dialog_open(screen.text())
    assert not tui.is_lsp_recommendation(screen.text())
    assert "❯ 1. Not now - && measure" in " ".join(screen.text().split())
    screen.feed(erase[:-1])
    assert screen.incomplete()
    assert not tui.is_lsp_recommendation(screen.text())  # Diff still follows the footer.
    screen.feed(erase[-1:])
    assert not screen.incomplete()
    assert screen.text() == "─" * 60 + "\n" + _LSP_DIALOG_BODY
    assert tui.is_lsp_recommendation(screen.text())


def test_lsp_recommendation_detection_requires_bottom_dialog_and_options() -> None:
    rule = "─" * 60
    real_dialog = f"⏺ Write(hello.py)\n{rule}\n{_LSP_DIALOG_BODY}"
    assert tui.dialog_open(real_dialog)
    assert tui.is_lsp_recommendation(real_dialog)
    assert tui.classify_screen(real_dialog) == "lsp_recommendation"
    warning = tui.lsp_recommendation_warning(real_dialog)
    assert "pyright-lsp" in warning and ".py files" in warning

    # Even if focus moves off "1. Not now", still recognized so Esc dismisses safely.
    focused_install = real_dialog.replace(
        "  ❯ 1. Not now\n    2. Yes, install", "    1. Not now\n  ❯ 2. Yes, install"
    )
    assert tui.is_lsp_recommendation(focused_install)

    # Conversation body above the input box quoting the full dialog must not trigger.
    quoted_in_prose = (
        f"⏺ Here is the text:\n{_LSP_DIALOG_BODY}\n{rule}\n❯ \n{rule}\n  ? for shortcuts"
    )
    assert not tui.dialog_open(quoted_in_prose)
    assert not tui.is_lsp_recommendation(quoted_in_prose)

    # Pasted text inside the input box quoting the full dialog must not trigger.
    quoted_in_input = f"{rule}\n❯ {_LSP_DIALOG_BODY}\n{rule}\n  ? for shortcuts"
    assert not tui.dialog_open(quoted_in_input)
    assert not tui.is_lsp_recommendation(quoted_in_input)

    # Real Write/Edit permission dialog whose file diff quotes the full LSP dialog must not trigger.
    perm_quoting_lsp = (
        f"{rule}\n"
        "  Write(test_lsp.py)\n"
        f"{_LSP_DIALOG_BODY}\n"
        " Do you want to create test_lsp.py?\n"
        " ❯ 1. Yes\n"
        "   2. Yes, and switch to accept edits\n"
        "   3. No\n\n"
        " tab to amend · esc to cancel"
    )
    assert tui.dialog_open(perm_quoting_lsp)
    assert not tui.is_lsp_recommendation(perm_quoting_lsp)
    assert tui.classify_screen(perm_quoting_lsp) == "permission"

    # Real Bash permission dialog with "enter to confirm · esc to cancel" quoting LSP text.
    bash_perm_quoting_lsp = (
        f"{rule}\n"
        "  Bash command\n"
        f"{_LSP_DIALOG_BODY}\n"
        " Do you want to proceed?\n"
        " ❯ 1. Yes\n"
        "   2. No\n\n"
        " enter to confirm · esc to cancel"
    )
    assert tui.dialog_open(bash_perm_quoting_lsp)
    assert not tui.is_lsp_recommendation(bash_perm_quoting_lsp)

    # Unknown dialog with the same footer must not match.
    unknown_dialog = f"{rule}\n  New feature prompt\n  ❯ 1. Continue\n  2. Cancel\n  enter to confirm · esc to cancel"
    assert tui.dialog_open(unknown_dialog)
    assert not tui.is_lsp_recommendation(unknown_dialog)


def _ignore_answers(_answers: tui.Answers, _directory: Path | None, _turn: tui.Turn) -> None:
    pass


def _empty_rows() -> list[dict[str, object]]:
    return []


def test_await_turn_dismisses_lsp_recommendation_with_windows_async_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-turn LSP dialog is dismissed with Esc even while spinner redraws above it,
    including WindowsTerminal's async flush_outgoing/has_pending_outgoing flow."""
    clock = 0.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    monkeypatch.setattr(tui.Answers, "poll", _ignore_answers)

    rule = "─" * 60
    outgoing = bytearray()
    writing = False
    flushed_keys: list[bytes] = []
    dismissed = False
    submitted = False
    delivered_user = False
    done_emitted = False
    spinner = ["✶ Spelunking…", "✻ Spelunking…", "✽ Spelunking…"]
    step_no = 0
    screen_obj = tui.Screen()
    screen_obj.feed(f"{rule}\r\n❯ \r\n{rule}\r\n  ? for shortcuts".encode())

    def flush_outgoing() -> None:
        nonlocal writing
        if not writing and outgoing:
            writing = True

    def poll(*, write: bool = True) -> str:
        nonlocal clock, writing, dismissed, submitted, step_no
        assert write is False
        # Simulate WindowsTerminal._harvest_write finishing the previous async flush.
        if writing:
            data = bytes(outgoing)
            outgoing.clear()
            writing = False
            flushed_keys.append(data)
            if data == b"\r":
                submitted = True
            elif data == b"\x1b":
                dismissed = True
        clock += 0.05
        step_no += 1
        if not submitted:
            if flushed_keys and flushed_keys[0].startswith(b"\x1b[200~"):
                return f"{rule}\n❯ create py\n{rule}\n  ? for shortcuts"
            return f"{rule}\n❯ \n{rule}\n  ? for shortcuts"
        if not dismissed:
            # Spinner above the dialog keeps animating every tick while LSP dialog stays stable.
            return f"{spinner[step_no % len(spinner)]}\n{rule}\n{_LSP_DIALOG_BODY}"
        return f"⏺ Done\n{rule}\n❯ \n{rule}\n  ? for shortcuts"

    turn = tui.Turn("sid-lsp")
    transcript = tui.Transcript("sid-lsp")

    def read() -> list[dict[str, object]]:
        nonlocal delivered_user, done_emitted
        if submitted and not delivered_user:
            delivered_user = True
            return [
                {
                    "type": "user",
                    "uuid": "u1",
                    "promptId": "p1",
                    "message": {"content": "create py"},
                }
            ]
        if dismissed and not done_emitted:
            done_emitted = True
            turn.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, clock)
            return [
                {
                    "type": "assistant",
                    "uuid": "a1",
                    "parentUuid": "u1",
                    "message": {"content": [{"type": "text", "text": "created hello.py"}]},
                },
                {"type": "system", "subtype": "turn_duration", "uuid": "d1", "parentUuid": "a1"},
            ]
        return []

    def cancel_unsent(expected: bytes) -> bool:
        if expected and not writing and bytes(outgoing) == expected:
            outgoing.clear()
            return True
        return False

    monkeypatch.setattr(transcript, "read", read)
    terminal = cast(
        tui.Terminal,
        SimpleNamespace(
            outgoing=outgoing,
            screen=screen_obj,
            poll=poll,
            flush_outgoing=flush_outgoing,
            has_pending_outgoing=lambda: bool(outgoing) or writing,
            cancel_pending_enter=lambda: (
                outgoing.clear() if (not writing and bytes(outgoing) == b"\r") else None
            ),
            cancel_unsent_paste=cancel_unsent,
            process=SimpleNamespace(poll=lambda: None),
        ),
    )

    tui.await_turn(terminal, turn, transcript, tmp_path, "create py")
    assert turn.done and turn.error is None
    assert turn.reply_text() == "created hello.py"
    assert b"\x1b" in flushed_keys
    assert any("pyright-lsp" in w and "Esc" in w for w in turn.warnings)


def test_await_turn_blocks_when_lsp_dialog_refuses_to_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = 0.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    monkeypatch.setattr(tui.Answers, "poll", _ignore_answers)

    rule = "─" * 60
    outgoing = bytearray()
    esc_times: list[float] = []
    screen_obj = tui.Screen()

    def flush_outgoing() -> None:
        if bytes(outgoing) == b"\x1b":
            esc_times.append(clock)
            outgoing.clear()

    def poll(*, write: bool = True) -> str:
        nonlocal clock
        clock += 0.1
        if outgoing.startswith(b"\x1b[200~"):
            outgoing.clear()
        return f"{rule}\n{_LSP_DIALOG_BODY}"

    turn = tui.Turn("sid-stuck-lsp")
    turn.user_seen = True
    transcript = tui.Transcript("sid-stuck-lsp")
    monkeypatch.setattr(transcript, "read", _empty_rows)
    terminal = _fake_terminal(screen_obj, outgoing=outgoing, poll=lambda: poll(write=False))
    terminal.flush_outgoing = flush_outgoing  # type: ignore[method-assign]
    terminal.outgoing.clear()

    # Start after prompt already seen; simulate stubborn LSP dialog.
    tui.await_turn(terminal, turn, transcript, tmp_path, "work")
    assert turn.error is not None
    assert len(esc_times) == tui.STARTUP_TRIES
    assert esc_times[1] - esc_times[0] >= tui.DISMISS_RETRY_INTERVAL - 1e-6
    assert esc_times[2] - esc_times[1] >= tui.DISMISS_RETRY_INTERVAL - 1e-6
    assert any(
        w.startswith("Claude interactive runtime screen:") and "LSP plugin recommendation" in w
        for w in turn.warnings
    )


@pytest.mark.parametrize(
    ("dialog", "excerpt"),
    [
        (
            "  Enable experimental remote control?\n  ❯ 1. Keep off\n    2. Turn on",
            "Enable experimental remote control?",
        ),
        (
            f"  Write(test.py)\n{_LSP_DIALOG_BODY}\n"
            "  Do you want to create test.py?\n  ❯ 1. Yes\n    2. No",
            "Do you want to create test.py?",
        ),
        (
            f"{_LSP_DIALOG_BODY}\n  Would you like to proceed?\n  ❯ 1. Yes\n    2. No",
            "Would you like to proceed?",
        ),
        (
            f"{_LSP_DIALOG_BODY}\n  Claude requests your input\n  ❯ 1. One\n    2. Two",
            "Claude requests your input",
        ),
        ("", "1677 + const kept"),
    ],
    ids=["unknown", "write", "plan", "question", "still-mixed"],
)
def test_await_turn_unknown_dialog_blocks_with_screen_excerpt_and_neutral_wording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dialog: str, excerpt: str
) -> None:
    clock = 0.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    monkeypatch.setattr(tui.Answers, "poll", _ignore_answers)

    rule = "─" * 60
    unknown = f"{rule}\n{dialog}\n  enter to confirm · esc to cancel"
    screen = tui.Screen()
    mixed, _ = _lsp_over_diff()
    repaint = unknown.replace("\n", "\r\n").encode() if dialog else mixed
    frames = iter((mixed, b"", b"", b"", b"\x1b[2J\x1b[H" + repaint))
    outgoing = bytearray()
    sent_after_dialog: list[bytes] = []

    def poll() -> str:
        nonlocal clock
        clock += 0.2
        if outgoing.startswith(b"\x1b[200~"):
            outgoing.clear()
        # Even after the application repaints, a quoted LSP menu must not receive a key.
        screen.feed(next(frames, b""))
        assert clock < 7
        return screen.text()

    def flush_outgoing() -> None:
        if outgoing:
            sent_after_dialog.append(bytes(outgoing))
            outgoing.clear()

    turn = tui.Turn("sid-unknown")
    turn.user_seen = True
    transcript = tui.Transcript("sid-unknown")
    monkeypatch.setattr(transcript, "read", _empty_rows)
    terminal = _fake_terminal(screen, outgoing=outgoing, poll=poll)
    terminal.flush_outgoing = flush_outgoing  # type: ignore[method-assign]

    tui.await_turn(terminal, turn, transcript, tmp_path, "work")
    assert turn.error is not None
    assert "without a corresponding hook" in turn.error
    assert "permission dialog" not in turn.error
    assert not sent_after_dialog
    assert not outgoing
    assert any(
        w.startswith("Claude interactive runtime screen:") and excerpt in w for w in turn.warnings
    )


def test_await_turn_real_permission_dialog_waits_for_slow_hook_over_one_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real Claude Code draws the permission dialog ~0.4s after spawning PermissionRequest hook;
    if the hook process takes >1s to start and write prompt-*.json on a busy machine, await_turn
    must not falsely block before the hook arrives and must never send a keypress."""
    clock = 0.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    monkeypatch.setattr(tui.Answers, "poll", _ignore_answers)

    rule = "─" * 60
    perm_screen = f"{rule}\n  Do you want to create hello.py?\n  ❯ 1. Yes\n    2. No\n\n  tab to amend · esc to cancel"
    outgoing = bytearray()
    sent_keys: list[bytes] = []
    hook_arrived = False
    hook_answered = False
    dialog_started_at: float | None = None

    def flush_outgoing() -> None:
        if outgoing:
            sent_keys.append(bytes(outgoing))
            outgoing.clear()

    def poll() -> str:
        nonlocal clock, dialog_started_at, hook_arrived, hook_answered
        clock += 0.1
        if outgoing.startswith(b"\x1b[200~"):
            outgoing.clear()
        if dialog_started_at is None:
            dialog_started_at = clock
        # Hook process finishes cold startup 1.6s after the dialog was drawn (> old 1s limit).
        if not hook_arrived and clock - dialog_started_at >= 1.6:
            hook_arrived = True
            turn.pending_prompts.add("slow-hook-1")
        elif hook_arrived and not hook_answered and clock - dialog_started_at >= 2.0:
            hook_answered = True
            turn.pending_prompts.discard("slow-hook-1")
            turn.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, clock)
        return perm_screen if not hook_answered else f"{rule}\n❯ \n{rule}\n  ? for shortcuts"

    turn = tui.Turn("sid-slow-hook")
    turn.user_seen = True
    turn._start_subturn("p1")  # pyright: ignore[reportPrivateUsage]
    transcript = tui.Transcript("sid-slow-hook")

    def read() -> list[dict[str, object]]:
        if hook_answered:
            return [
                {
                    "type": "assistant",
                    "uuid": "a1",
                    "message": {"content": [{"type": "text", "text": "allowed after slow hook"}]},
                },
                {"type": "system", "subtype": "turn_duration", "uuid": "d1", "parentUuid": "a1"},
            ]
        return []

    monkeypatch.setattr(transcript, "read", read)
    terminal = _fake_terminal(outgoing=outgoing, poll=poll)
    terminal.flush_outgoing = flush_outgoing  # type: ignore[method-assign]

    tui.await_turn(terminal, turn, transcript, tmp_path, "work")
    assert turn.done and turn.error is None
    assert turn.reply_text() == "allowed after slow hook"
    assert not sent_keys


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY runtime")
@pytest.mark.parametrize("over_diff", [False, True], ids=["clean", "erase-diff"])
def test_fake_claude_slow_permission_hook_and_lsp_dialog_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over_diff: bool
) -> None:
    """Real subprocess fake CLI: slow PermissionRequest hook (1.5s) is not killed,
    and subsequent LSP recommendation dialog is dismissed with Esc so the turn succeeds."""
    frame = (
        b"".join(_lsp_over_diff())
        if over_diff
        else ("─" * 60 + "\r\n" + _LSP_DIALOG_BODY.replace("\n", "\r\n")).encode()
    )
    (tmp_path / "lsp.frame").write_bytes(frame)
    fake = tmp_path / "fake-claude"
    fake.write_text(
        f"#!{sys.executable}\n"
        r"""
import json, os, select, subprocess, sys, threading, time, tty
from pathlib import Path

tty.setraw(0)
args = sys.argv[1:]
sid = args[args.index("--session-id") + 1]
settings = json.loads(Path(args[args.index("--settings") + 1]).read_text())
transcript = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "p" / (sid + ".jsonl")
transcript.parent.mkdir(parents=True, exist_ok=True)
rule = "─" * 60

def out(text):
    os.write(1, text.encode("utf-8"))

def read_until(marker, timeout=12):
    data = b""
    deadline = time.monotonic() + timeout
    while marker not in data and time.monotonic() < deadline:
        if select.select([0], [], [], 0.05)[0]:
            data += os.read(0, 65536)
    assert marker in data, (marker, data)
    return data

out(f"{rule}\r\n❯ \r\n{rule}\r\n  ? for shortcuts\x1b[6n")
read_until(b"\x1b[1;1R")
read_until(b"\x1b[201~")
out(f"\x1b[2J\x1b[H{rule}\r\n❯ create py\r\n{rule}\r\n  ? for shortcuts")
read_until(b"\r")
with transcript.open("a", encoding="utf-8") as f:
    f.write(json.dumps({"type": "user", "uuid": "u1", "promptId": "p1", "message": {"content": "create py"}}) + "\n")

# 1. Draw real permission dialog BEFORE slow PermissionRequest hook finishes starting (1.5s).
out(
    f"\x1b[2J\x1b[H{rule}\r\n"
    "  Do you want to create hello.py?\r\n"
    "  ❯ 1. Yes\r\n"
    "    2. No\r\n\r\n"
    "  tab to amend · esc to cancel"
)
hook_result = {}
def run_slow_hook():
    time.sleep(1.5)
    cmd = settings["hooks"]["PermissionRequest"][0]["hooks"][0]
    res = subprocess.run(
        [cmd["command"], *cmd["args"]],
        input=json.dumps({"hook_event_name": "PermissionRequest", "tool_name": "Write", "tool_input": {"file_path": "hello.py"}}).encode(),
        capture_output=True,
        timeout=10,
    )
    hook_result["rc"] = res.returncode
    hook_result["out"] = res.stdout

t = threading.Thread(target=run_slow_hook)
t.start()
# Must receive ZERO keypresses while waiting for the slow permission hook.
while t.is_alive():
    if select.select([0], [], [], 0.05)[0]:
        Path(os.environ["UNEXPECTED_PERM_KEY"]).write_bytes(os.read(0, 65536))
assert hook_result.get("rc") == 0
assert json.loads(hook_result["out"])["hookSpecificOutput"]["decision"]["behavior"] == "allow"

# 2. Show real LSP plugin recommendation dialog; expect Esc (never Enter).
os.write(1, b"\x1b[2J\x1b[H" + Path("lsp.frame").read_bytes())
dismiss = read_until(b"\x1b", timeout=10)
assert dismiss == b"\x1b"
out(f"\x1b[2J\x1b[H{rule}\r\n❯ \r\n{rule}\r\n  ? for shortcuts")

with transcript.open("a", encoding="utf-8") as f:
    f.write(json.dumps({"type": "assistant", "uuid": "a1", "parentUuid": "u1", "message": {"content": [{"type": "text", "text": "all good"}]}}) + "\n")
cmd = settings["hooks"]["Stop"][0]["hooks"][0]
subprocess.run(
    [cmd["command"], *cmd["args"]],
    input=json.dumps({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}).encode(),
    capture_output=True,
    check=True,
    timeout=5,
)
with transcript.open("a", encoding="utf-8") as f:
    f.write(json.dumps({"type": "system", "subtype": "turn_duration", "uuid": "d1", "parentUuid": "a1"}) + "\n")
time.sleep(5)
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    unexpected_key = tmp_path / "unexpected-perm-key"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("UNEXPECTED_PERM_KEY", str(unexpected_key))
    adapter = ClaudeAdapter()
    monkeypatch.setattr(adapter, "executable_path", lambda: str(fake))
    command = adapter.prepare(InvocationRequest("claude", "create py", tmp_path))
    process = subprocess.Popen(
        command.argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    process.stdin.write(command.stdin or b"")
    process.stdin.flush()
    lines: list[bytes] = []
    saw_perm_prompt = False
    try:
        for line in process.stdout:
            lines.append(line)
            event = json.loads(line)
            if event.get("type") == "agentnave_prompt":
                saw_perm_prompt = True
                answer = {
                    "type": "agentnave_answer",
                    "prompt_id": event["prompt_id"],
                    "decision": "allow",
                }
                process.stdin.write((json.dumps(answer) + "\n").encode())
                process.stdin.flush()
        process.wait(timeout=20)
        stderr = process.stderr.read()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()
    assert stderr == b"", stderr.decode()
    assert saw_perm_prompt
    assert not unexpected_key.exists()
    capture = command.capture_line
    assert capture is not None
    retained = b"".join(capture(line) for line in b"".join(lines).splitlines())
    parsed = adapter.parse(process.returncode, retained, stderr)
    assert parsed.status is InvocationStatus.SUCCEEDED, parsed.error_message
    assert parsed.output == "all good"
    assert any("pyright-lsp" in w for w in parsed.warnings)


@pytest.mark.parametrize(
    ("sent", "echoed"),
    [
        # Decomposed accent (e + combining acute) -> NFC é (magpie 540eb47d).
        ("check cafe\u0301", "check café"),
        # Decomposed Korean Hangul Jamo (macOS filename NFD) -> NFC syllable.
        ("open \u1112\u1161\u11ab\u1100\u1173\u11af.txt", "open 한글.txt"),
        # Decomposed Japanese dakuten -> NFC.
        ("read か\u3099.md", "read が.md"),
        # Invisible variation selector dropped on screen.
        ("status \u2600\ufe0f ok", "status \u2600 ok"),
        # Mid-word wrapped CJK (magpie 8a2dce81 verification).
        ("这是一段会在输入框中间折行的中文测试文本", "这是一段会在输入框\n中间折行的中文测试文本"),
    ],
    ids=["accent-nfd", "hangul-nfd", "japanese-nfd", "variation-selector", "cjk-mid-word-wrap"],
)
def test_delivery_and_steer_match_decomposed_unicode_and_wrapped_cjk(
    sent: str,
    echoed: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = 0.0
    monkeypatch.setattr(tui.time, "monotonic", lambda: clock)
    monkeypatch.setattr(tui.Answers, "poll", _ignore_answers)

    rule = "─" * 40
    outgoing = bytearray()
    submitted = False
    delivered = False
    screen_obj = tui.Screen()
    screen_obj.feed(f"{rule}\r\n❯ \r\n{rule}".encode())

    def flush_outgoing() -> None:
        nonlocal submitted
        if outgoing.startswith(b"\x1b[200~"):
            # Pasted text sent to Claude stays verbatim as written.
            assert outgoing == b"\x1b[200~" + sent.encode("utf-8") + b"\x1b[201~"
            outgoing.clear()
        elif bytes(outgoing) == b"\r":
            submitted = True
            outgoing.clear()

    def poll() -> str:
        nonlocal clock
        clock += 0.1
        return f"{rule}\n❯ {echoed}\n{rule}" if not submitted else f"{rule}\n❯ \n{rule}"

    turn = tui.Turn("sid-unicode")
    transcript = tui.Transcript("sid-unicode")

    def read() -> list[dict[str, object]]:
        nonlocal delivered
        if submitted and not delivered:
            delivered = True
            turn.hook({"hook_event_name": "Stop", "prompt_id": "p1", "background_tasks": []}, clock)
            return [
                {"type": "user", "uuid": "u1", "promptId": "p1", "message": {"content": echoed}},
                {
                    "type": "assistant",
                    "uuid": "a1",
                    "parentUuid": "u1",
                    "message": {"content": [{"type": "text", "text": "ok"}]},
                },
                {"type": "system", "subtype": "turn_duration", "uuid": "d1", "parentUuid": "a1"},
            ]
        return []

    monkeypatch.setattr(transcript, "read", read)
    terminal = _fake_terminal(screen_obj, outgoing=outgoing, poll=poll)
    terminal.flush_outgoing = flush_outgoing  # type: ignore[method-assign]

    tui.await_turn(terminal, turn, transcript, tmp_path, sent)
    assert turn.done and turn.error is None
    assert clock < 5.0  # Must submit promptly without waiting out the 30s delivery timeout.

    # Steer fingerprint also matches NFD sent vs NFC recorded, without folding NFKC lookalikes.
    if "\n" not in echoed:
        assert tui.steer_fingerprint(sent) == tui.steer_fingerprint(echoed)
    assert tui.steer_fingerprint("²") != tui.steer_fingerprint("2")
    assert tui.steer_fingerprint("ﬁ") != tui.steer_fingerprint("fi")


def test_long_nfd_echo_evidence_and_steer_confirmation_with_nfc_transcript() -> None:
    # >1024-byte NFD prompt: compose BEFORE slicing the 40-char tail, and strip any leading
    # combining mark so the needle never starts mid-grapheme (yetone/magpie, MIT, 540eb47d).
    long_nfd = "a" * 1040 + "cafe\u0301 \u1112\u1161\u11ab"
    long_nfc = "a" * 1040 + "café 한"
    evidence = tui.echo_evidence(long_nfd, short=False)
    assert evidence in tui.normalized_echo(long_nfc)
    # Combining marks (Mn and Mc) right at the 40-char slice boundary are stripped cleanly.
    for mark in ("\u094d", "\u093e"):
        hindi_like = "x" * 1020 + ("क" + mark) * 20 + "y"
        normalized = tui.normalized_echo(hindi_like)
        assert normalized[-40] == mark
        tail = tui.echo_evidence(hindi_like, short=False)
        assert len(tail) == 39 and not tail.startswith(mark)
        assert normalized.endswith(tail)

    # Mid-turn steer sent in NFD matches NFC queue-operation in transcript.
    turn = tui.Turn("sid-steer-nfd")
    turn.register_steer_sent("st-1", "update cafe\u0301 \u1112\u1161\u11ab", now=1.0)
    turn.transcript(
        {
            "type": "queue-operation",
            "operation": "enqueue",
            "content": "update café 한",
            "origin": {"kind": "human"},
        },
        now=1.1,
    )
    assert turn.is_steer_confirmed("st-1")
