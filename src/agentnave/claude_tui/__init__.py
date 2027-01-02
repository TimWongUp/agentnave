"""One interactive Claude turn, normalized to stream-json. Stdlib only.

Launched with ``python -I -m agentnave.claude_tui run`` inside the invocation's supervisor group.
No process here creates a session or process group; the supervisor owns the tree.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from agentnave.claude_tui.hooks import (
    HELPER,
    INTERACTION_TOOLS,
    MODE_HELD,
    PRINT_PARITY,
    Answers,
    atomic_json,
    hook_main,
    hook_reply,
    mode_hook,
    mode_of,
    mode_warning,
    modes_unavailable,
    prompt_event,
    read_hooks,
    tier_consent,
    with_mode,
    write_settings,
)
from agentnave.claude_tui.screen import (
    ANSI,
    CHOICES,
    REPOSITORY_QUESTION,
    RULE,
    TRUST_FOLDER_AND_REPOSITORY,
    TRUST_REPOSITORY,
    Screen,
    bottom_choices,
    classify_screen,
    clean_paste,
    cold_resume_warning,
    dialog_open,
    dialog_region,
    echo_evidence,
    has_paste_badge,
    in_input_box,
    input_history,
    input_ready,
    input_text,
    is_lsp_recommendation,
    lsp_recommendation_warning,
    normalized_echo,
    selected,
    workspace_matches,
)
from agentnave.claude_tui.terminal import (
    STRIP_ENV,
    Terminal,
    child_environment,
    signal_groups,
    spawned_groups,
)
from agentnave.claude_tui.turn import (
    PAIR_TIMEOUT,
    QUEUED_STEER_GRACE,
    STEER_END_GRACE,
    Transcript,
    Turn,
    blocked,
    drop_empty_session,
    emit,
    emit_steer_ack,
    is_task_notification,
    is_user_prompt,
    object_dict,
    steer_fingerprint,
    transcript_event,
    unauthenticated,
)
from agentnave.dispatch_prompt import SLASH_GUARD
from agentnave.temp_dir import usable_temp_dir

# One import path for the adapter and tests.
__all__ = [
    "ANSI",
    "Answers",
    "CHOICES",
    "HELPER",
    "INTERACTION_TOOLS",
    "MODE_HELD",
    "PAIR_TIMEOUT",
    "PRINT_PARITY",
    "QUEUED_STEER_GRACE",
    "RULE",
    "STEER_END_GRACE",
    "STRIP_ENV",
    "Screen",
    "Terminal",
    "Transcript",
    "Turn",
    "atomic_json",
    "blocked",
    "child_environment",
    "classify_screen",
    "clean_paste",
    "cold_resume_warning",
    "dialog_open",
    "dialog_region",
    "drop_empty_session",
    "echo_evidence",
    "emit",
    "emit_steer_ack",
    "hook_main",
    "hook_reply",
    "is_lsp_recommendation",
    "is_task_notification",
    "is_user_prompt",
    "lsp_recommendation_warning",
    "mode_hook",
    "mode_of",
    "mode_warning",
    "modes_unavailable",
    "normalized_echo",
    "object_dict",
    "prompt_event",
    "read_hooks",
    "selected",
    "signal_groups",
    "spawned_groups",
    "steer_fingerprint",
    "tier_consent",
    "transcript_event",
    "unauthenticated",
    "with_mode",
    "write_settings",
]

STARTUP_TIMEOUT = 60.0


# A startup screen is answered once it has stayed drawn this long: a key sent while a menu is
# first drawn can be lost to its redraw, and Enter on the trust menu's default exits.
SETTLE = 0.3
# Screens that end the run must stay drawn longer still: while a resume redraws in pieces, the
# assistant text still scrolling in can quote `/login` or trust words before the real frame.
END_SETTLE = 1.0
# The input box must stay stable across several 50 ms polls, even if the banner animates.
READY_SETTLE = 0.35
# Real Claude Code draws a permission dialog ~0.4 s after spawning its PermissionRequest hook,
# before the hook process finishes starting. Five seconds avoids falsely blocking genuine
# permission dialogs when Python hook cold start slows down under load while still failing fast
# on truly unhandled modals.
UNHANDLED_DIALOG_TIMEOUT = 5.0
# Wait longer after an Esc dismiss attempt so a busy Ink redraw never lets a retry Esc land on
# the running turn and trigger `esc to interrupt`.
DISMISS_RETRY_INTERVAL = 1.0


# Onboarding screens answered with their default, and the key that answers each.
ONBOARDING_KEYS = {"onboarding_enter": b"\r", "onboarding_skip": b"\x1b"}


STARTUP_TRIES = 3


def read_initial_prompt() -> str:
    # No buffered read-ahead: later answer lines stay on the descriptor for Answers.poll.
    line = bytearray()
    while chunk := os.read(0, 1):
        if chunk == b"\n":
            break
        line.extend(chunk)
    value = object_dict(json.loads(line))
    prompt = value.get("prompt")
    if not isinstance(prompt, str):
        raise ValueError("first stdin line must contain a prompt string")
    return prompt


BLOCKING_SCREENS = {
    "mode_consent": "permission tier confirmation dialog is still shown",
    "permission": "unexpected startup permission dialog; handle it in Claude Code",
}


@dataclass
class Startup:
    """Answers Claude Code's startup screens, each once it has settled."""

    terminal: Terminal
    turn: Turn
    previous: str = ""
    stable_since: float = 0.0
    revision: int | None = 0
    tries: dict[str, int] = field(default_factory=dict[str, int])

    def press(self, kind: str, key: bytes) -> bool:
        self.tries[kind] = self.tries.get(kind, 0) + 1
        if self.tries[kind] > STARTUP_TRIES * (2 if kind in CHOICES else 1):
            blocked(self.turn, f"{kind} screen stayed after answering it", self.previous)
            return False
        self.terminal.outgoing.extend(key)
        self.stable_since = time.monotonic()
        return True

    def choose(self, kind: str, screen: str, label: str | None = None) -> bool:
        default, move, warning = CHOICES[kind]
        label = label or default
        if not selected(screen, label):
            if kind == "trust" and screen.splitlines()[0].strip().lower() == label:
                move = b"\x1b[A"
            return self.press(kind, move)
        warning = warning.format(cwd=os.getcwd())
        if label == TRUST_REPOSITORY:
            warning = warning.replace("its folder trust prompt", "its repository trust prompt")
        elif label == TRUST_FOLDER_AND_REPOSITORY:
            warning = warning.replace(
                "its folder trust prompt", "its folder and repository trust prompt"
            )
        if warning not in self.turn.warnings:
            self.turn.warnings.append(warning)
        return self.press(kind, b"\r")

    def step(self, screen: str) -> bool | None:
        """True once ready, False when blocked, None to keep waiting."""
        now = time.monotonic()
        previous, self.previous = self.previous, screen
        if self.terminal.screen.incomplete() or self.terminal.has_pending_outgoing():
            self.revision = None  # Start a fresh ready interval on the next complete frame.
            self.stable_since = now
            return None
        last_revision, self.revision = self.revision, self.terminal.screen.revision
        kind = classify_screen(screen)
        if kind == "ready":
            ready = input_ready(screen) and not dialog_open(screen)
            # Only a visible change above the box (e.g. /snow) can be discounted.
            # A text-identical redraw could still be the start of a menu.
            if ready and screen != previous and last_revision is not None:
                changed = dialog_region(screen, include_rule=True) != dialog_region(
                    previous, include_rule=True
                )
            else:
                changed = screen != previous or self.revision != last_revision
            if changed:
                self.stable_since = now
            return True if ready and now - self.stable_since >= READY_SETTLE else None
        if screen != previous:
            self.stable_since = now
        if now - self.stable_since < SETTLE:
            return None  # Half-drawn frames can show any text.
        # Fatal screens wait out the longer settle so a redraw in pieces cannot trip them.
        settled_end = now - self.stable_since >= END_SETTLE
        if kind == "login":
            if not settled_end:
                return None
            unauthenticated(self.turn)
            return False
        if kind in BLOCKING_SCREENS:
            if not settled_end:
                return None
            blocked(self.turn, BLOCKING_SCREENS[kind])
            return False
        if kind == "trust" and not workspace_matches(dialog_region(screen), os.getcwd()):
            if not settled_end:
                return None
            blocked(self.turn, "workspace trust screen does not match cwd", screen)
            return False
        if kind in ("trust", "external_imports"):
            # Only the dialog's own lines count: the conversation and the input box can quote
            # the same words, and a cursor there is not the menu's.
            choices = "" if in_input_box(screen) else bottom_choices(dialog_region(screen))
            affirmatives = {CHOICES[kind][0]}
            negatives = ("no, disable external imports",)
            if kind == "trust" and REPOSITORY_QUESTION.search(dialog_region(screen)):
                affirmatives = {TRUST_REPOSITORY}
                negatives = ("no, exit",)
            elif kind == "trust":
                affirmatives.add(TRUST_FOLDER_AND_REPOSITORY)
                negatives = (
                    "no, exit",
                    "no, continue without these permissions",
                    "no, continue without this folder's plugins and agent hooks",
                )
            labels = [line.replace("❯", "").strip() for line in choices.lower().splitlines()]
            affirmative = next((label for label in labels if label in affirmatives), None)
            if (
                len(labels) != 2
                or affirmative is None
                or not set(labels) & set(negatives)
                or choices.count("❯") != 1
                or not any(selected(choices, label) for label in labels)
            ):
                if not settled_end:
                    return None
                blocked(self.turn, "unrecognized startup confirmation choice", screen)
                return False
            return None if self.choose(kind, choices, affirmative) else False
        if kind in CHOICES:
            return None if self.choose(kind, screen) else False
        if kind in ONBOARDING_KEYS:
            return None if self.press(kind, ONBOARDING_KEYS[kind]) else False
        if kind == "cold_resume":
            if (warning := cold_resume_warning(screen)) not in self.turn.warnings:
                self.turn.warnings.append(warning)
            return None if self.press(kind, b"\x1b") else False
        if kind == "summary":
            # Esc on the summary resume menu resumes the full session as-is, exactly like a cold
            # resume prompt: nothing is compressed and no preference is written.
            warning = (
                "Claude Code offered to resume from a summary; dismissed with Esc to resume the "
                "full session as-is"
            )
            if warning not in self.turn.warnings:
                self.turn.warnings.append(warning)
            return None if self.press(kind, b"\x1b") else False
        return None


def await_ready(
    terminal: Terminal,
    turn: Turn,
    answers: Answers | None = None,
    directory: Path | None = None,
) -> bool:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    startup = Startup(terminal, turn, stable_since=time.monotonic())
    while time.monotonic() < deadline:
        state = startup.step(terminal.poll())
        if directory is not None:
            read_hooks(directory, turn, include_prompts=False)
        if answers is not None:
            answers.poll(None, turn)
            answers.reject_all("Claude interactive runtime is still starting up")
        if state is not None:
            return state
        if terminal.process.poll() is not None:
            blocked(turn, "Claude exited before becoming ready", startup.previous)
            return False
    screen = startup.previous
    quiet_ms = int((time.monotonic() - startup.stable_since) * 1000)
    blocked(
        turn,
        "startup timed out without becoming ready; handle the screen in Claude Code "
        f"(kind={classify_screen(screen)}, input_ready={input_ready(screen)}, "
        f"menu={dialog_open(screen)}, frame_complete={not terminal.screen.incomplete()}, "
        f"quiet_ms={quiet_ms})",
        screen,
    )
    return False


@dataclass(slots=True)
class _SteerSender:
    """Delivers boss-authorized mid-turn steers via PTY paste without touching open dialogs."""

    steer_id: str | None = None
    paste_frame: bytes = b""
    payload_len: int = 0
    short: bool = True
    evidence: str = ""
    before_paste: str | None = None
    before_history: tuple[str, ...] = ()
    allow_embedded_rules: bool = False
    pasted_at: float | None = None
    echoed_at: float | None = None
    saw_echo: bool = False
    submitted_at: float | None = None
    last_submit_at: float | None = None
    retry_count: int = 0
    aborted_submit: bool = False

    def _reset(self) -> None:
        self.steer_id = None
        self.paste_frame = b""
        self.payload_len = 0
        self.short = True
        self.evidence = ""
        self.before_paste = None
        self.before_history = ()
        self.allow_embedded_rules = False
        self.pasted_at = None
        self.echoed_at = None
        self.saw_echo = False
        self.submitted_at = None
        self.last_submit_at = None
        self.retry_count = 0
        self.aborted_submit = False

    def _paste_in_input(self, screen: str) -> tuple[bool, bool]:
        echo = input_text(
            screen,
            history=self.before_history,
            allow_embedded_rules=self.allow_embedded_rules,
        )
        if echo is None or echo == self.before_paste:
            return False, False
        if has_paste_badge(echo):
            return True, True
        if self.evidence and self.evidence in normalized_echo(echo):
            return True, False
        return False, False

    def on_dialog_pause(self, terminal: Terminal, turn: Turn) -> None:
        """Pause or abort pending steer submission across a dialog or hook prompt.

        If zero bytes of the paste were ever sent to PTY (e.g. queued behind cursor replies),
        cancel cleanly and emit rejected. Once any paste bytes have touched PTY, never emit
        rejected; cancel any unsent bare Enter and stop blind submit/retry timers.
        """
        if self.steer_id is None:
            return
        if self.pasted_at is None and terminal.cancel_unsent_paste(self.paste_frame):
            turn.cancel_unsent_steer(self.steer_id)
            emit_steer_ack(
                self.steer_id,
                "rejected",
                reason="Claude interactive dialog opened before steer was sent",
            )
            self._reset()
            return
        terminal.cancel_pending_enter()
        if self.pasted_at is None and terminal.has_pending_outgoing():
            # A multi-chunk paste was partially written: wait for the closing bracketed-paste
            # trailer to finish draining after the dialog closes, without sending blind Enter.
            self.aborted_submit = True
            return
        self._reset()

    def step(
        self,
        terminal: Terminal,
        turn: Turn,
        answers: Answers,
        now: float,
        screen: str | None = None,
    ) -> None:
        if terminal.screen.incomplete():
            return
        view = terminal.screen.text() if screen is None else screen
        if self.steer_id is not None:
            if self.aborted_submit:
                if not terminal.has_pending_outgoing():
                    self._reset()
                return
            if turn.is_steer_confirmed(self.steer_id):
                self._reset()
            else:
                if not terminal.has_pending_outgoing() and self.pasted_at is None:
                    self.pasted_at = now
                if self.submitted_at is None and self.pasted_at is not None:
                    size_delay = self.payload_len / (64 * 1024)
                    present, badge = self._paste_in_input(view)
                    if present:
                        self.saw_echo = True
                        self.echoed_at = now if self.echoed_at is None else self.echoed_at
                        paste_delay = 0.0 if self.short and not badge else max(0.5, size_delay)
                        ready_at = max(self.echoed_at + 0.15, self.pasted_at + paste_delay)
                    else:
                        self.echoed_at = None
                        fallback_delay = max(0.25 if self.short else 0.6, size_delay)
                        ready_at = self.pasted_at + fallback_delay
                    if now >= ready_at:
                        terminal.outgoing.extend(b"\r")
                        self.submitted_at = now
                        self.last_submit_at = now
                elif self.submitted_at is not None and not terminal.has_pending_outgoing():
                    last = self.submitted_at if self.last_submit_at is None else self.last_submit_at
                    present, _ = self._paste_in_input(view)
                    if present:
                        self.saw_echo = True
                    max_retries = 2 if present else 1
                    retry_interval = 1.0 if present else 1.5
                    # If the paste was visible before Enter and has now cleared from the input box,
                    # Claude already accepted the submit; do not send blind extra Enters.
                    if (
                        not (self.saw_echo and not present)
                        and self.retry_count < max_retries
                        and now - last >= retry_interval
                    ):
                        terminal.outgoing.extend(b"\r")
                        self.retry_count += 1
                        self.last_submit_at = now
                    elif now - self.submitted_at >= 3.5:
                        self._reset()
        if self.steer_id is None and answers.steers and not terminal.has_pending_outgoing():
            if turn.has_ending_hold():
                answers.reject_all("Current turn is ending")
                return
            steer_id, message = answers.steers.popleft()
            cleaned = clean_paste(message, busy=True)
            if not steer_fingerprint(cleaned):
                emit_steer_ack(
                    steer_id, "rejected", reason="steer message is empty after sanitization"
                )
                return
            payload = cleaned.encode("utf-8")
            frame = b"\x1b[200~" + payload + b"\x1b[201~"
            short = len(payload) <= 1024 and "\n" not in cleaned
            turn.register_steer_sent(steer_id, cleaned, now)
            terminal.outgoing.extend(frame)
            self.steer_id = steer_id
            self.paste_frame = frame
            self.payload_len = len(payload)
            self.short = short
            self.evidence = echo_evidence(cleaned, short=short)
            self.before_paste = input_text(view)
            self.before_history = input_history(view)
            self.allow_embedded_rules = RULE.search(cleaned) is not None


@dataclass(slots=True)
class _InitialDelivery:
    """Delivers the initial task prompt and retries Enter until confirmed in transcript."""

    before_paste: str | None
    before_history: tuple[str, ...]
    allow_embedded_rules: bool
    size_delay: float
    short: bool
    evidence: str
    started: float
    pasted_at: float | None = None
    echoed_at: float | None = None
    submitted_at: float | None = None
    last_submit_at: float | None = None

    def step(self, terminal: Terminal, turn: Turn, screen: str, now: float) -> bool:
        if not terminal.outgoing and self.pasted_at is None:
            self.pasted_at = now
        if self.submitted_at is None and self.pasted_at is not None:
            echo = input_text(
                screen,
                history=self.before_history,
                allow_embedded_rules=self.allow_embedded_rules,
            )
            if echo is None or echo == self.before_paste:
                echo = ""
            badge = has_paste_badge(echo)
            if badge or (self.evidence and self.evidence in normalized_echo(echo)):
                self.echoed_at = now if self.echoed_at is None else self.echoed_at
                paste_delay = 0.0 if self.short and not badge else max(0.6, self.size_delay)
                if now >= max(self.echoed_at + 0.15, self.pasted_at + paste_delay):
                    terminal.outgoing.extend(b"\r")
                    self.submitted_at = now
                    self.last_submit_at = now
            else:
                self.echoed_at = None
        elif (
            self.submitted_at is not None
            and self.last_submit_at is not None
            and now - self.last_submit_at >= 3
        ):
            terminal.outgoing.extend(b"\r")
            self.last_submit_at = now
        if now - self.started > 30 + 2 * self.size_delay:
            blocked(turn, "task delivery was not confirmed in the transcript")
            return False
        return True


@dataclass(slots=True)
class _LspDialogDismisser:
    """Dismisses Claude Code's non-permission LSP plugin recommendation modal with Esc."""

    region: str = ""
    stable_since: float = 0.0
    tries: int = 0
    pending_esc: bool = False

    def reset(self, terminal: Terminal) -> None:
        if self.pending_esc:
            terminal.cancel_unsent_paste(b"\x1b")
        self.region = ""
        self.stable_since = 0.0
        self.tries = 0
        self.pending_esc = False

    def step(self, terminal: Terminal, turn: Turn, screen: str, now: float) -> bool:
        """Handle a confirmed bottom LSP recommendation modal; False delegates to unhandled."""
        if not is_lsp_recommendation(screen):
            self.reset(terminal)
            return False
        if self.pending_esc:
            if not terminal.screen.incomplete():
                terminal.flush_outgoing()
            if not terminal.has_pending_outgoing():
                self.pending_esc = False
                self.stable_since = now
            return True
        if terminal.screen.incomplete() or terminal.has_pending_outgoing():
            self.stable_since = now
            return False
        current_region = dialog_region(screen, include_rule=True)
        if current_region != self.region:
            self.region = current_region
            self.stable_since = now
            return True
        wait = DISMISS_RETRY_INTERVAL if self.tries > 0 else SETTLE
        if now - self.stable_since < wait:
            return True
        self.tries += 1
        if self.tries > STARTUP_TRIES:
            blocked(turn, "LSP plugin recommendation dialog stayed after dismissing it", screen)
            return True
        warning = lsp_recommendation_warning(screen)
        if warning not in turn.warnings:
            turn.warnings.append(warning)
        terminal.outgoing.extend(b"\x1b")
        self.pending_esc = True
        terminal.flush_outgoing()
        if not terminal.has_pending_outgoing():
            self.pending_esc = False
            self.stable_since = now
        return True


def await_turn(
    terminal: Terminal,
    turn: Turn,
    transcript: Transcript,
    directory: Path,
    prompt: str,
    answers: Answers | None = None,
) -> None:
    paste = clean_paste(prompt, slash_guard=SLASH_GUARD)
    payload = paste.encode()
    before_screen = terminal.screen.text()
    short = len(payload) <= 1024 and "\n" not in paste
    delivery = _InitialDelivery(
        before_paste=input_text(before_screen),
        before_history=input_history(before_screen),
        allow_embedded_rules=RULE.search(paste) is not None,
        size_delay=len(payload) / (64 * 1024),
        short=short,
        evidence=echo_evidence(paste, short=short),
        started=time.monotonic(),
    )
    terminal.outgoing.extend(b"\x1b[200~" + payload + b"\x1b[201~")
    dialog_since: float | None = None
    answers = answers or Answers()
    steer_sender = _SteerSender()
    lsp_dismisser = _LspDialogDismisser()
    last_bg: dict[str, object] | None = None
    while True:
        screen = terminal.poll(write=False)
        now = time.monotonic()
        read_hooks(directory, turn, now)
        answers.poll(directory, turn)
        for row in transcript.read():
            turn.transcript(row, now)
        turn.poll_timeout(now)
        bg = turn.background_state_event(now)
        if bg != last_bg and (last_bg is not None or bg["waiting"]):
            emit(bg)
            last_bg = bg
        if turn.mode_blocked:
            answers.drain_and_reject(
                turn, "Claude interactive runtime is restarting in fallback permission mode"
            )
            return
        if turn.error or (turn.done and not turn.pending_prompts):
            answers.drain_and_reject(turn, "Current turn has already ended")
            if turn.done and not turn.has_reply() and not turn.error:
                turn.error = "Claude turn ended without an assistant message"
            return
        if terminal.process.poll() is not None:
            for row in transcript.read():
                turn.transcript(row, now)
            answers.drain_and_reject(turn, "Claude exited before steer could be sent")
            turn.error = f"Claude exited unexpectedly with status {terminal.process.returncode}"
            return
        if turn.pending_prompts:
            answers.reject_all(
                "A native CLI prompt is pending; answer it before sending a live steer"
            )
            steer_sender.on_dialog_pause(terminal, turn)
            lsp_dismisser.reset(terminal)
            dialog_since = None
            delivery.echoed_at = None
            continue
        if dialog_open(screen):
            answers.reject_all("Claude interactive dialog is open; cannot send live steer")
            steer_sender.on_dialog_pause(terminal, turn)
            delivery.echoed_at = None
            if lsp_dismisser.step(terminal, turn, screen, now):
                dialog_since = None
                if turn.error:
                    answers.drain_and_reject(turn, "Current turn has already ended")
                    return
                continue
            dialog_since = dialog_since or now
            if now - dialog_since > UNHANDLED_DIALOG_TIMEOUT:
                blocked(turn, "unexpected dialog without a corresponding hook request", screen)
                return
            continue
        lsp_dismisser.reset(terminal)
        dialog_since = None
        if not terminal.screen.incomplete():
            terminal.flush_outgoing()
        if not turn.user_seen:
            answers.reject_all("Initial prompt has not been confirmed in the transcript yet")
            if not delivery.step(terminal, turn, screen, now):
                return
        else:
            steer_sender.step(terminal, turn, answers, now, screen)
        if not terminal.screen.incomplete():
            terminal.flush_outgoing()


def run_attempt(
    executable: str,
    turn: Turn,
    transcript: Transcript,
    args: list[str],
    prompt: str,
    check_mode: bool,
    answers: Answers | None = None,
    fast: bool | None = None,
) -> None:
    terminal: Terminal | None = None
    turn_finished = False
    turn.mode_blocked = False
    base_dir = os.environ.get("AGENTNAVE_CLAUDE_TMP") or None
    if not base_dir or not Path(base_dir).is_dir():
        base_dir = str(usable_temp_dir())
    directory = Path(tempfile.mkdtemp(prefix="agentnave-claude-", dir=base_dir))
    try:
        args = [*args, "--settings", str(write_settings(directory, args, check_mode, fast))]
        if sys.platform == "win32":
            from agentnave.claude_tui.windows_terminal import WindowsTerminal

            terminal = cast(Terminal, WindowsTerminal(executable, args))
        else:
            terminal = Terminal(executable, args)
        if await_ready(terminal, turn, answers, directory):
            await_turn(terminal, turn, transcript, directory, prompt, answers)
        read_hooks(directory, turn)
        turn_finished = (
            turn.transcript_finished
            and not turn.pending_prompts
            and not turn.error
            and not turn.mode_blocked
        )
    finally:
        try:
            if terminal is not None:
                terminal.close(turn_finished=turn_finished)
        finally:
            # Best effort: a file still held open on Windows must not turn the turn into a failure.
            shutil.rmtree(directory, ignore_errors=True)


def run_main(
    executable: str,
    session_id: str | None,
    extra: list[str],
    prompt: str,
    fallback: str | None = None,
    fast: bool | None = None,
) -> int:
    turn = Turn(session_id or str(uuid.uuid4()))
    answers = Answers()
    emit({"type": "system", "subtype": "init", "session_id": turn.session_id})
    transcript: Transcript | None = None
    try:
        if not os.path.isabs(executable):
            raise ValueError("Claude executable must be an absolute path")
        if any(c in turn.session_id for c in ("/", "\\")):
            raise ValueError("invalid session id")
        transcript = Transcript(turn.session_id)
        requested = mode_of(extra)
        modes = [requested] if fallback is None else [requested, fallback]
        for mode in modes:
            session = ["--resume" if session_id else "--session-id", turn.session_id]
            args = [*session, *(with_mode(extra, mode) if mode != requested else extra)]
            run_attempt(
                executable, turn, transcript, args, prompt, fallback is not None, answers, fast
            )
            if not turn.mode_blocked or mode == modes[-1]:
                break
            if session_id is None:
                # The interactive runtime cannot resume a session whose only prompt was held
                # back, so a new session restarts under a new ID and drops the empty one.
                drop_empty_session(transcript)
                turn.session_id = str(uuid.uuid4())
                transcript = Transcript(turn.session_id)
                emit({"type": "system", "subtype": "init", "session_id": turn.session_id})
        if turn.mode_blocked and fallback is not None:
            blocked(turn, modes_unavailable(requested, fallback))
        elif (
            fallback is not None
            and not turn.error
            and (warning := mode_warning(requested, fallback, turn.mode))
        ):
            turn.warnings.append(warning)
    except (OSError, ValueError) as exc:
        blocked(turn, str(exc))
    answers.drain_and_reject(turn, "Current turn has already ended")
    # A new session that never got its prompt leaves nothing to resume.
    if session_id is None and turn.error and transcript and drop_empty_session(transcript):
        turn.session_id = ""
    emit(turn.result())
    return 1 if turn.error else 0


def terminate(signum: int, _frame: object) -> None:
    # Let finally blocks reap Claude and remove private hook files on cancellation.
    raise SystemExit(128 + signum)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--claude", required=True)
    run.add_argument("--resume")
    run.add_argument("--fallback")
    run.add_argument("--fast", choices=("on", "off"))
    run.add_argument("extra", nargs=argparse.REMAINDER)
    hook = sub.add_parser("hook")
    hook.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.command == "hook":
        return hook_main(args.directory)
    signal.signal(signal.SIGTERM, terminate)
    extra = cast(list[str], args.extra)
    extra = extra[1:] if extra[:1] == ["--"] else extra
    fast = None if args.fast is None else args.fast == "on"
    return run_main(args.claude, args.resume, extra, read_initial_prompt(), args.fallback, fast)
