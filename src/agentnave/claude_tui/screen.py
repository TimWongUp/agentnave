"""Reading the Claude Code screen: what it shows and which menu choice is selected."""

from __future__ import annotations

import codecs
import os
import re
import unicodedata
from pathlib import Path

# CSI, OSC and DCS strings, then any other escape: optional intermediates and a final byte
# (DECSC `\x1b7`, keypad `\x1b=`, charset `\x1b(B`). An unknown one must never stall the screen.
ANSI = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|P[^\x1b]*\x1b\\|(?![\[\]P])[ -/]*[0-~])"
)

# Bidi controls Claude Code 2.1.332+ rejects inside a paste.
_BIDI = frozenset({0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)})
# Messages typed as a command rather than prose: `!` is Bash mode, the rest quit Claude Code.
_EXIT_WORDS = frozenset({"exit", "quit", ":q", ":q!", ":wq", ":wq!"})


def _strip_format(text: str) -> str:
    """Drop every Unicode Cf character (zero-width joiners, marks and bidi controls)."""
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def _is_unshown(c: str) -> bool:
    """Characters Claude Code or the terminal may omit when echoing pasted text."""
    cp = ord(c)
    if cp < 0x80:
        return False
    return (
        unicodedata.category(c) == "Cf"
        or 0xFE00 <= cp <= 0xFE0F
        or 0xE0100 <= cp <= 0xE01EF
        or cp == 0x034F
    )


def normalized_echo(text: str) -> str:
    """NFC-composed text without invisible format/variation chars or whitespace, for matching
    pasted text against Claude Code's echoed input (adapted from yetone/magpie, MIT, 540eb47d)."""
    composed = unicodedata.normalize("NFC", "".join(c for c in text if not _is_unshown(c)))
    return "".join(composed.split())


def echo_evidence(paste: str, *, short: bool) -> str:
    """Normalized needle used to detect `paste` in Claude Code's input box without altering what
    is sent to Claude Code (adapted from yetone/magpie, MIT, 540eb47d)."""
    normalized = normalized_echo(paste) or "".join(paste.split())
    if short or len(normalized) <= 40:
        return normalized
    tail = normalized[-40:]
    # Avoid starting the tail on a combining mark whose base character was sliced off.
    i = 0
    while i < len(tail) and unicodedata.category(tail[i]) in ("Mn", "Me", "Mc"):
        i += 1
    return tail[i:] or tail


def _keep_paste_char(c: str) -> bool:
    if c in "\n\t":
        return True
    value = ord(c)
    # C0 controls, DEL, C1 controls and the bidi controls Claude Code refuses in a paste.
    return value >= 32 and not 0x7F <= value <= 0x9F and value not in _BIDI


def clean_paste(text: str, *, busy: bool = False, slash_guard: str = "\n") -> str:
    text = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\u2028", "\n")
        .replace("\u2029", "\n")
    )
    text = "".join(c for c in text if _keep_paste_char(c))
    # Inspect with Unicode Cf stripped so zero-width characters cannot disguise a command prefix
    # or exit word (Claude Code strips Cf internally), while keeping Cf (such as emoji ZWJ) intact
    # in the pasted body. Mid-turn queued messages have leading whitespace trimmed by Claude Code,
    # so busy steers use a plain header line instead of a bare newline (from yetone/magpie, MIT).
    head = _strip_format(text).strip()
    if head.startswith(("/", "!", "#", "&")) or head.lower() in _EXIT_WORDS:
        if busy:
            return "[user message]\n" + text
        return (slash_guard if head.startswith("/") else "\n") + text
    return text


RULE = re.compile(r"─{20,}")
PASTE_BADGE = re.compile(r"\[Pasted text(?:[ #:][^\]\n]*)?\]", re.IGNORECASE)


REPOSITORY_QUESTION = re.compile(r"^[ \t]*trust this repository\?[ \t]*$", re.I | re.M)


def workspace_matches(text: str, cwd: str) -> bool:
    """Accept only one complete path displayed before the trust choices, besides the
    repository Claude names when the folder belongs to one: that must be cwd's own."""
    text = ANSI.sub("", text)
    question = REPOSITORY_QUESTION.search(text)
    before_choices = (
        text
        if question
        else re.split(r"(?:yes, i trust this folder|no, exit)", text, flags=re.I)[0]
    )
    lines = [line.strip() for line in before_choices.splitlines()]
    # agy 1.5 prints "Accessing workspace: <path>"; Claude prints the path on its own line.
    paths = [line.removeprefix("Accessing workspace:").strip() for line in lines]
    paths = [path for path in map(os.path.expanduser, paths) if os.path.isabs(path)]
    if question:
        # Repository-only trust names one directory directly below the question.
        directory = text[question.end() :].lstrip().partition("\n")[0].strip()
        return paths == [os.path.expanduser(directory)] and _same(paths[0], cwd)
    # Claude 2.1.33x adds "This folder is part of the repository at:" and that repository's
    # root on the next line; trusting the folder then trusts the whole repository.
    named = next(
        (i for i, line in enumerate(lines) if line.lower().startswith("this folder is part of")), -1
    )
    if len(paths) == 2 and 0 <= named < len(lines) - 1 and lines[named + 1] == paths[1]:
        if not _same(paths[1], repository_root(cwd)):
            return False
        paths = paths[:1]
    return len(paths) == 1 and _same(paths[0], cwd)


def _same(path: str | None, other: str | None) -> bool:
    try:
        return path is not None and other is not None and os.path.samefile(path, other)
    except OSError:
        return False


def repository_root(cwd: str) -> str | None:
    """The main checkout of the repository cwd is in, also from a linked worktree."""
    from agentnave.isolated.repo import IsolationError, decode_git_path, run_git

    try:
        line = run_git(
            ["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=Path(cwd), timeout=5
        ).line
    except IsolationError:
        return None
    found = Path(decode_git_path(line))
    return str(found.parent) if found.name == ".git" else None


def dialog_region(text: str, *, include_rule: bool = False) -> str:
    """The dialog or input box, optionally including its upper border.

    The conversation above the last rule before the cursor can quote any dialog's words.
    """
    lines = ANSI.sub("", text).splitlines()
    cursor = max((i for i, line in enumerate(lines) if "❯" in line), default=len(lines))
    rule = max((i for i in range(cursor) if RULE.fullmatch(lines[i].strip())), default=-1)
    start = rule if include_rule and rule >= 0 else rule + 1
    return "\n".join(lines[start:])


def in_input_box(text: str) -> bool:
    """The last cursor sits above the input box's lower border: in typed or pasted text."""
    lines = ANSI.sub("", text).splitlines()
    cursor = max((i for i, line in enumerate(lines) if "❯" in line), default=len(lines))
    return any(RULE.fullmatch(line.strip()) for line in lines[cursor + 1 :])


def input_ready(text: str) -> bool:
    """The bare prompt or a single prompt row in a fully drawn input box."""
    if text.strip() == "❯":
        return True
    lines = [line.strip() for line in dialog_region(text).splitlines() if line.strip()]
    # The prompt row can contain Claude's startup placeholder suggestion.
    return len(lines) >= 2 and lines[0].startswith("❯") and RULE.fullmatch(lines[1]) is not None


def has_paste_badge(text: str) -> bool:
    """Match Claude's paste badge even when PTY wrapping splits it across rows."""
    return any(
        PASTE_BADGE.search(candidate) is not None
        for candidate in (text, text.replace("\n", ""), " ".join(text.splitlines()))
    )


def _border_starts(lines: list[str], lower: int) -> list[int]:
    return [
        u
        for u in range(lower - 1)
        if RULE.fullmatch(lines[u].strip()) and lines[u + 1].lstrip().startswith("❯")
    ]


def input_history(text: str) -> tuple[str, ...]:
    """Lines above the live input box before a paste, so same-width history rules are ignored."""
    lines = ANSI.sub("", text).splitlines()
    lower = max((i for i, line in enumerate(lines) if RULE.fullmatch(line.strip())), default=-1)
    if lower <= 0:
        return ()
    candidates = _border_starts(lines, lower)
    if not candidates:
        return ()
    lower_width = len(lines[lower].strip())
    same_width = [u for u in candidates if len(lines[u].strip()) == lower_width]
    upper = same_width[-1] if same_width else candidates[-1]
    return tuple(lines[:upper]) if upper > 0 else ()


def _strip_history(lines: list[str], history: tuple[str, ...]) -> list[str]:
    for k in range(len(history)):
        cut = len(history) - k
        if (
            cut + 1 < len(lines)
            and tuple(lines[:cut]) == history[k:]
            and RULE.fullmatch(lines[cut].strip())
            and lines[cut + 1].lstrip().startswith("❯")
        ):
            return lines[cut:]
    return lines


def input_text(
    text: str,
    *,
    history: tuple[str, ...] = (),
    allow_embedded_rules: bool = False,
) -> str | None:
    """Read the live prompt without the surrounding conversation or input border."""
    lines = _strip_history(ANSI.sub("", text).splitlines(), history)
    lower = max((i for i, line in enumerate(lines) if RULE.fullmatch(line.strip())), default=-1)
    start: int | None = None
    end = len(lines)
    if lower > 0:
        candidates = _border_starts(lines, lower)
        if candidates:
            lower_width = len(lines[lower].strip())
            same_width = [u for u in candidates if len(lines[u].strip()) == lower_width]
            matched = same_width or candidates
            start = (matched[0] if allow_embedded_rules else matched[-1]) + 1
            end = lower
    if start is None:
        region = dialog_region(text).splitlines()
        for i, raw in enumerate(region):
            if raw.lstrip().startswith("❯"):
                lines = region
                start = i
                end = max(
                    (j for j in range(i + 1, len(lines)) if RULE.fullmatch(lines[j].strip())),
                    default=len(lines),
                )
                break
    if start is None:
        return None
    first = lines[start].lstrip()[1:].strip()
    words = [first, *(following.strip() for following in lines[start + 1 : end])]
    return "\n".join(words).strip()


def bottom_choices(region: str) -> str:
    """A two-choice dialog's own choices: the two lines right above its "Enter to confirm"
    footer. Text the dialog quotes above them (a command preview, a file) can say anything."""
    lines = [line.strip() for line in ANSI.sub("", region).splitlines() if line.strip()]
    if len(lines) < 3 or not lines[-1].lower().startswith("enter to confirm"):
        return ""
    return "\n".join(lines[-3:-1])


def dialog_open(text: str) -> bool:
    """A menu is open: its footer is the screen's last line, below anything Claude or the task
    text says. The input box's footer is the status line instead."""
    region = dialog_region(text)
    footer = region.lower().splitlines()[-1:] or [""]
    # A footer below the lower border can still belong to a menu. Quoted input lies above it.
    return any(
        s in footer[0] for s in ("esc to cancel", "enter to confirm", "enter to select")
    ) or (
        not in_input_box(text)
        and classify_screen(text) == "permission"
        and re.search(r"❯\s*\d+\.", region) is not None
    )


_LSP_OPTION_PREFIX = re.compile(r"^\d+\.\s*")
_LSP_CHOICES = frozenset(
    {
        "not now",
        "yes, install",
        "never for this plugin",
        "disable all lsp recommendations",
    }
)


def _lsp_dialog_lines(text: str) -> tuple[list[str], int] | None:
    """Locate Claude Code's bottom LSP plugin recommendation modal, or return None.

    Anchored strictly to the dialog footer, its four choices, its question line, and its title
    above them inside `dialog_region`, so quoted text in prose, the input box, or a real
    permission dialog's preview can never match.
    """
    if in_input_box(text):
        return None
    lines = [
        line.strip() for line in ANSI.sub("", dialog_region(text)).splitlines() if line.strip()
    ]
    if len(lines) < 7:
        return None
    # A redraw can erase old text beside the choices before it reaches the footer.
    if " ".join(lines[-1].lower().split()) != "enter to confirm · esc to cancel":
        return None
    option_lines = lines[-5:-1]
    if not any("❯" in line for line in option_lines):
        return None
    labels = frozenset(
        _LSP_OPTION_PREFIX.sub("", line.replace("❯", "").strip()).lower() for line in option_lines
    )
    if labels != _LSP_CHOICES:
        return None
    if lines[-6].lower() != "install this lsp plugin?":
        return None
    search_start = max(0, len(lines) - 20)
    title_idx = next(
        (
            i
            for i in range(len(lines) - 7, search_start - 1, -1)
            if lines[i].lower() == "lsp plugin recommendation"
        ),
        -1,
    )
    return (lines, title_idx) if title_idx >= 0 else None


def is_lsp_recommendation(text: str) -> bool:
    """Whether the bottom dialog region is Claude Code's non-permission LSP recommendation modal."""
    return _lsp_dialog_lines(text) is not None


def lsp_recommendation_warning(text: str) -> str:
    found = _lsp_dialog_lines(text)
    plugin = ""
    triggered = ""
    if found is not None:
        lines, title_idx = found
        for line in lines[title_idx + 1 : -6]:
            lowered = line.lower()
            if lowered.startswith("plugin:") and not plugin:
                plugin = line.split(":", 1)[1].strip()
            elif lowered.startswith("triggered by:") and not triggered:
                triggered = line.split(":", 1)[1].strip()
    details = ", ".join(
        part
        for part in (
            plugin,
            f"triggered by {triggered}" if triggered else "",
        )
        if part
    )
    suffix = f" ({details})" if details else ""
    return (
        f"Claude Code showed an LSP plugin recommendation{suffix}; "
        "dismissed with Esc without installing or changing Claude settings"
    )


def classify_screen(text: str) -> str:
    """Dialogs take precedence over the prompt, including the prompt inside a menu."""
    if is_lsp_recommendation(text):
        return "lsp_recommendation"
    lowered = dialog_region(text).lower()
    if "allow external claude.md file imports?" in lowered:
        return "external_imports"
    if (
        (REPOSITORY_QUESTION.search(lowered) and bottom_choices(lowered))
        or "trust this folder" in lowered
        or "do you trust" in lowered
    ):
        return "trust"
    if (
        "resume from summary" in lowered
        or "resume full session as-is" in lowered
        or "resuming from a summary uses less" in lowered
    ):
        return "summary"
    if "resume this conversation?" in lowered:
        return "cold_resume"
    if "choose the text style" in lowered or (
        "security notes" in lowered and "press enter to continue" in lowered
    ):
        return "onboarding_enter"
    if "terminal setup?" in lowered:
        return "onboarding_skip"
    if "do you want to use this api key" in lowered:
        return "api_key"
    if "bypass permissions mode" in lowered and "i accept" in lowered:
        return "mode_consent"
    if any(
        s in lowered
        for s in (
            "select login method",
            "/login",
            "paste code here",
        )
    ):
        return "login"
    if any(
        s in lowered
        for s in (
            "do you want to proceed",
            "do you want to make this edit",
            "do you want to run",
            "do you want to create",
            "yes, and don't ask again",
            "enter to select",
            "would you like to proceed",
            "requests your input",
        )
    ):
        return "permission"
    if "enter to confirm" in lowered or "press enter to continue" in lowered:
        return "unknown"
    return "ready" if "❯" in lowered else "unknown"


def selected(text: str, label: str) -> bool:
    """Whether the menu's cursor is on the choice labelled exactly `label`."""
    return any(
        "❯" in line and line.replace("❯", "").strip() == label
        for line in ANSI.sub("", text).lower().splitlines()
    )


# Claude 2.1.33x's trust answer for a folder inside a repository, which trusts the repository too.
TRUST_FOLDER_AND_REPOSITORY = "yes, i trust this folder and its repository"
TRUST_REPOSITORY = "yes, i trust this repository"

# Menus whose default is to refuse: the answer, the key that moves to it, and the warning.
CHOICES = {
    "trust": (
        "yes, i trust this folder",
        b"\x1b[B",
        "Claude Code now trusts {cwd}: the interactive runtime accepted its folder trust prompt",
    ),
    "api_key": (
        "yes",
        b"\x1b[A",
        "Claude Code now uses ANTHROPIC_API_KEY from the environment: the interactive runtime "
        "approved it as -p would use it",
    ),
    "external_imports": (
        "yes, allow external imports",
        b"\x1b[B",
        "Claude Code approved external CLAUDE.md imports, including future imports",
    ),
}


def cold_resume_warning(text: str) -> str:
    flat = " ".join(ANSI.sub("", text).split())
    match = re.search(r"This conversation has been inactive.*?5-hour usage limit\.", flat, re.I)
    return match.group(0) if match else "Claude displayed a cold conversation resume usage warning."


class Screen:
    """Small VT screen view for Ink's cursor moves and erases, not a terminal emulator.

    Stripping ANSI from a rolling log alone leaves erased dialogs on the screen and
    would mistake a dismissed resume menu for a live one. Ignore styling and OSC.
    """

    def __init__(self) -> None:
        self.lines = [[" "] * 200 for _ in range(50)]
        self.row = 0
        self.col = 0
        self.pending = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.revision = 0

    def incomplete(self) -> bool:
        return bool(self.pending or self.decoder.getstate()[0])

    def feed(self, data: bytes) -> int:
        if data:
            self.revision += 1
        self.pending += self.decoder.decode(data)
        queries = 0
        while self.pending:
            if self.pending.startswith("\x1b"):
                match = ANSI.match(self.pending)
                if match is None:
                    if len(self.pending) < 256:
                        break  # An escape sequence split across PTY reads.
                    match = re.match(r"\x1b", self.pending)  # Unterminated: drop the ESC only.
                    assert match is not None
                code = match.group(0)
                self.pending = self.pending[len(code) :]
                if code == "\x1b[6n":
                    queries += 1
                self.escape(code)
            else:
                char, self.pending = self.pending[0], self.pending[1:]
                self.character(char)
        return queries

    def character(self, char: str) -> None:
        if char == "\r":
            self.col = 0
        elif char == "\n":
            self.row += 1
        elif char == "\b":
            self.col = max(0, self.col - 1)
        elif char >= " " and char != "\x7f":
            category = unicodedata.category(char)
            if category in ("Mn", "Me", "Cf"):
                if self.col:
                    line = self.lines[self.row]
                    previous = self.col - 1
                    if line[previous] == "":
                        previous -= 1
                    line[previous] += char
                return
            wide = category != "Cn" and unicodedata.east_asian_width(char) in ("W", "F")
            width = 2 if wide else 1
            if self.col + width > 200:
                self.col = 0
                self.row += 1
            self.scroll()
            end = self.col + width
            self._clear_split_chars(self.col, end)
            line = self.lines[self.row]
            line[self.col] = char
            if wide:
                line[self.col + 1] = ""  # Reserve a column without adding text.
            self.col = end
        self.scroll()

    def _clear_split_chars(self, start: int, end: int) -> None:
        """Blank the surviving halves of wide characters cut by a column edit."""
        line = self.lines[self.row]
        if start < len(line) and line[start] == "":
            line[start - 1] = " "
        if end < len(line) and line[end] == "":
            line[end] = " "

    def scroll(self) -> None:
        if self.row >= 50:
            self.lines.pop(0)
            self.lines.append([" "] * 200)
            self.row = 49

    def escape(self, code: str) -> None:
        if not code.startswith("\x1b["):
            return
        command = code[-1]
        params = code[2:-1]
        if params and not all(c.isdigit() or c == ";" for c in params):
            return
        values = [int(v or 0) for v in params.split(";")]
        n = values[0] or 1
        if command in ("H", "f"):
            self.row = min(49, max(0, n - 1))
            self.col = min(199, max(0, (values[1] or 1) - 1)) if len(values) > 1 else 0
        elif command in ("A", "B"):
            self.row = max(0, min(49, self.row + (n if command == "B" else -n)))
        elif command in ("C", "D"):
            self.col = max(0, min(199, self.col + (n if command == "C" else -n)))
        elif command == "G":
            self.col = min(199, n - 1)
        elif command == "J":
            start = 0 if values[0] in (1, 2, 3) else self.row
            end = self.row + 1 if values[0] == 1 else 50
            for row in range(start, end):
                self.lines[row] = [" "] * 200
        elif command == "X" and len(values) == 1:
            # ECH blanks cells in place. Ignoring it leaves the previous diff beside a menu.
            end = min(self.col + n, 200)
            self._clear_split_chars(self.col, end)
            self.lines[self.row][self.col : end] = [" "] * (end - self.col)
        elif command == "K":
            start = 0 if values[0] in (1, 2) else min(self.col, 200)
            end = min(self.col + 1, 200) if values[0] == 1 else 200
            self._clear_split_chars(start, end)
            self.lines[self.row][start:end] = [" "] * (end - start)

    def text(self) -> str:
        return "\n".join("".join(line).rstrip() for line in self.lines).strip()
