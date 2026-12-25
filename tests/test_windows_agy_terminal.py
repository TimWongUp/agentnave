# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownVariableType=false
"""Exercise Antigravity interactive mode over Windows ConPTY without invoking real agy."""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

import pytest

from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.core import InvocationManager
from agentnave.models import InvocationRequest, InvocationStatus
from agentnave.processes import spawn_process, terminate_process_tree

_CID = "11111111-2222-3333-4444-555555555555"


@pytest.mark.skipif(os.name != "nt", reason="Windows pseudoconsole")
@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.asyncio
@pytest.mark.usefixtures("agy_tui_adapter")
async def test_windows_agy_helper_runs_new_and_resumed_turn_over_conpty(
    resumed: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    if resumed:
        old = home / ".gemini" / "antigravity-cli" / "brain" / _CID / ".system_generated" / "logs"
        old.mkdir(parents=True)
        (old / "transcript_full.jsonl").write_text(
            json.dumps({"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "earlier"})
            + "\n",
            encoding="utf-8",
        )

    fake = tmp_path / "fake_agy.py"
    fake.write_text(
        r"""import ctypes, json, msvcrt, os, sys, time
from pathlib import Path
from ctypes import wintypes

if "--version" in sys.argv:
    print("1.5.11")
    sys.exit(0)

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.SetConsoleOutputCP(65001)
kernel.SetConsoleCP(65001)
kernel.GetStdHandle.restype = wintypes.HANDLE
handle = kernel.GetStdHandle(-10)
mode = wintypes.DWORD()
assert kernel.GetConsoleMode(handle, ctypes.byref(mode))
assert kernel.SetConsoleMode(handle, (mode.value & ~6) | 0x200)
msvcrt.setmode(0, os.O_BINARY)
msvcrt.setmode(1, os.O_BINARY)

args = sys.argv[1:]
settings = json.loads(args[args.index("--settings") + 1])
assert any(os.path.samefile(p, os.getcwd()) for p in settings["trustedWorkspaces"])
assert "--dangerously-skip-permissions=true" in args
assert os.environ.get("AGY_CLI_OSC7501") == "on"
assert os.environ.get("AGY_CLI_OSC7501_MESSAGES") == "brief"
assert "AGENTNAVE_AGY_TMP" not in os.environ

resumed = "--conversation" in args
cid = args[args.index("--conversation") + 1] if resumed else "22222222-2222-3333-4444-555555555555"
transcript = Path.home() / ".gemini/antigravity-cli/brain" / cid / ".system_generated/logs/transcript_full.jsonl"
transcript.parent.mkdir(parents=True, exist_ok=True)
log = Path(args[args.index("--log-file") + 1])
log.write_text("Experiments refreshed after login\n", encoding="utf-8")

def send(text):
    os.write(1, text.encode("utf-8"))

def receive(marker):
    data = b""
    while marker not in data:
        chunk = os.read(0, 1)
        if not chunk:
            raise RuntimeError("input closed")
        data += chunk
    return data

def row(**fields):
    with transcript.open("a", encoding="utf-8") as output:
        output.write(json.dumps({"status": "DONE", **fields}, ensure_ascii=False) + "\n")

rule = "─" * 40
def box(text):
    send("\x1b[2J\x1b[H" + "\r\n".join(["Antigravity CLI", rule, text, rule, "? for shortcuts"]))

box(">")
pasted = receive(b"\x1b[201~")
assert b"\x1b[200~" in pasted
text = pasted.split(b"\x1b[200~", 1)[1].split(b"\x1b[201~", 1)[0].decode("utf-8")
assert "ask—note\n你好第一行\n第二行 hello" in text
box("> [Pasted text #1 +3 lines]")
receive(b"\r")
row(
    step_index=10,
    source="USER_EXPLICIT",
    type="USER_INPUT",
    content=f"<USER_REQUEST>{text}</USER_REQUEST>\n<ADDITIONAL_METADATA>",
)
if not resumed:
    with log.open("a", encoding="utf-8") as output:
        output.write(f"Created conversation {cid}\n")
send("\x1b]7501;state=working:app=antigravity\x07")
row(step_index=11, source="MODEL", type="PLANNER_RESPONSE", content="looking", tool_calls=[{"name": "run_command"}])
row(step_index=12, source="MODEL", type="GENERIC", content="ran")
row(step_index=13, source="MODEL", type="PLANNER_RESPONSE", content="完成中文回复", model="fake-model")
send("\x1b]7501;state=done:app=antigravity\x1b\\")
time.sleep(60)
""",
        encoding="utf-8",
    )
    wrapper = tmp_path / "fake-agy.cmd"
    wrapper.write_text(f'@"{sys.executable}" -X utf8 -u "{fake}" %*\r\n', encoding="utf-8")

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    adapter = AntigravityAdapter()
    monkeypatch.setattr(adapter, "executable_path", lambda: str(wrapper))
    command = adapter.prepare(
        InvocationRequest(
            "antigravity",
            "ask—note\n你好第一行\n第二行 hello",
            tmp_path,
            session_id=_CID if resumed else None,
            provider_options={"dangerously_skip_permissions": True},
        )
    )
    assert command.temp_dir_env == "AGENTNAVE_AGY_TMP"
    assert command.model_from_result_only

    supervised = await spawn_process(
        command.argv,
        tmp_path,
        unset_env=command.unset_env,
        extra_env={"AGENTNAVE_AGY_TMP": str(scratch)},
    )
    process = supervised.process
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    try:
        process.stdin.write(command.stdin or b"")
        await process.stdin.drain()
        process.stdin.close()
        stdout = await asyncio.wait_for(process.stdout.read(), timeout=30)
        stderr = await asyncio.wait_for(process.stderr.read(), timeout=10)
        await process.wait()
        completion = await supervised.completion
    finally:
        if process.returncode is None:
            await terminate_process_tree(process)

    assert stderr == b"", stderr.decode(errors="replace")
    assert process.returncode == 0, stdout.decode(errors="replace")
    assert completion.kind == "exit" and completion.returncode == 0

    capture = command.capture_line
    assert capture is not None
    retained = b"".join(capture(line) for line in stdout.splitlines())
    parsed = adapter.parse(process.returncode, retained, stderr)
    events = [cast(dict[str, object], json.loads(line)) for line in stdout.splitlines()]

    expected_cid = _CID if resumed else "22222222-2222-3333-4444-555555555555"
    assert parsed.status is InvocationStatus.SUCCEEDED
    assert parsed.output == "完成中文回复"
    assert parsed.session_id == expected_cid
    assert any(adapter.event_model(event) == "fake-model" for event in events)
    assert "earlier" not in stdout.decode(errors="replace")
    tools = [adapter.activity(event) for event in events]
    assert [a.state for a in tools if a is not None and a.kind == "tool"] == ["ACTIVE", "DONE"]
    assert not list(scratch.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows pseudoconsole")
@pytest.mark.asyncio
@pytest.mark.usefixtures("agy_tui_adapter")
async def test_cancelling_agy_invocation_stops_conpty_child_and_cleans_temp_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ctypes
    from ctypes import wintypes

    pid_file = tmp_path / "agy.pid"
    fake = tmp_path / "waiting_agy.py"
    fake.write_text(
        f"""import os, sys, time
from pathlib import Path
if "--version" in sys.argv:
    print("1.5.11")
    sys.exit(0)
Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
time.sleep(60)
""",
        encoding="utf-8",
    )
    wrapper = tmp_path / "waiting-agy.cmd"
    wrapper.write_text(f'@"{sys.executable}" -X utf8 -u "{fake}" %*\r\n', encoding="utf-8")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def executable(_adapter: AntigravityAdapter) -> str:
        return str(wrapper)

    monkeypatch.setattr(AntigravityAdapter, "executable_path", executable)

    kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    manager = InvocationManager()
    request = InvocationRequest(
        "antigravity",
        "hello",
        tmp_path,
        provider_options={"dangerously_skip_permissions": True},
    )
    invocation = manager.start(request)
    child_handle = None
    try:
        async with asyncio.timeout(15):
            while not (
                pid_file.exists() and list(tmp_path.glob("agentnave-invocation-*/agentnave-agy-*"))
            ):
                await asyncio.sleep(0.05)
        child_handle = kernel.OpenProcess(0x00100000, False, int(pid_file.read_text()))
        assert child_handle
        await manager.cancel(invocation)
        assert kernel.WaitForSingleObject(child_handle, 5000) == 0
        assert not list(tmp_path.glob("agentnave-invocation-*"))
    finally:
        if child_handle:
            kernel.CloseHandle(child_handle)
        await manager.shutdown()


@pytest.mark.skipif(os.name != "nt", reason="Windows pseudoconsole")
def test_conpty_paste_preserves_em_dash_and_cjk_for_read_console_input() -> None:
    import time

    from agentnave.claude_tui.windows_terminal import WindowsTerminal, conpty_paste

    sample = "ask—note–quote’“”…•─\n请记住暗号：西瓜42。"
    child = r"""import ctypes, os, sys
from ctypes import wintypes

k = ctypes.WinDLL("kernel32", use_last_error=True)
k.SetConsoleCP(65001)
k.SetConsoleOutputCP(65001)
h = k.GetStdHandle(-10)
m = wintypes.DWORD()
assert k.GetConsoleMode(h, ctypes.byref(m))
assert k.SetConsoleMode(h, (m.value & ~6) | 0x200)

class UChar(ctypes.Union):
    _fields_ = [("UnicodeChar", wintypes.WCHAR), ("AsciiChar", ctypes.c_char)]

class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("bKeyDown", wintypes.BOOL),
        ("wRepeatCount", wintypes.WORD),
        ("wVirtualKeyCode", wintypes.WORD),
        ("wVirtualScanCode", wintypes.WORD),
        ("uChar", UChar),
        ("dwControlKeyState", wintypes.DWORD),
    ]

class EventUnion(ctypes.Union):
    _fields_ = [("KeyEvent", KEY_EVENT_RECORD), ("pad", ctypes.c_byte * 16)]

class INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("_pad", wintypes.WORD), ("Event", EventUnion)]

os.write(1, b"READY\r\n")
chars = []
rec = INPUT_RECORD()
n = wintypes.DWORD()
while k.ReadConsoleInputW(h, ctypes.byref(rec), 1, ctypes.byref(n)):
    if rec.EventType == 1 and rec.Event.KeyEvent.bKeyDown:
        ch = rec.Event.KeyEvent.uChar.UnicodeChar
        if ch != "\x00":
            chars.append(ch)
            if "".join(chars).endswith("\x1b[201~"):
                break
os.write(
    1,
    ("GOT:" + "".join(chars).replace("\x1b", "<ESC>").replace("\n", "<LF>") + "\r\n").encode("utf-8"),
)
"""
    terminal = WindowsTerminal(sys.executable, ["-u", "-c", child])
    try:
        deadline = time.monotonic() + 10
        while "READY" not in terminal.poll() and time.monotonic() < deadline:
            pass
        terminal.outgoing.extend(conpty_paste(sample))
        text = ""
        while "GOT:" not in text and time.monotonic() < deadline:
            text = terminal.poll()
        expected = f"GOT:<ESC>[200~{sample.replace(chr(10), '<LF>')}<ESC>[201~"
        assert expected in text, text
    finally:
        terminal.close()


_USAGE_PANEL = (
    "└ Models & Quota\r\n"
    "GEMINI MODELS\r\n"
    "  Weekly Limit Remaining\r\n"
    "    [░░░░░░░░░░] 0.00%\r\n"
    "    Refreshes in 1d 2h 3m\r\n"
    "CLAUDE AND GPT MODELS\r\n"
    "  Five Hour Limit Remaining\r\n"
    "    [██████████] 100.00%\r\n"
    "    Quota available\r\n"
    "  ↑/↓ Scroll · esc Close"
)


@pytest.mark.skipif(os.name != "nt", reason="Windows pseudoconsole")
@pytest.mark.asyncio
@pytest.mark.usefixtures("agy_tui_adapter")
async def test_windows_agy_usage_query_reads_the_panel_over_conpty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave.usage_probe import run_usage_query

    fake = tmp_path / "fake_agy.py"
    fake.write_text(
        r"""import ctypes, json, msvcrt, os, sys, time
from ctypes import wintypes

if "--version" in sys.argv:
    print("1.5.20")
    sys.exit(0)

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.SetConsoleOutputCP(65001)
kernel.SetConsoleCP(65001)
kernel.GetStdHandle.restype = wintypes.HANDLE
handle = kernel.GetStdHandle(-10)
mode = wintypes.DWORD()
assert kernel.GetConsoleMode(handle, ctypes.byref(mode))
assert kernel.SetConsoleMode(handle, (mode.value & ~6) | 0x200)
msvcrt.setmode(0, os.O_BINARY)
msvcrt.setmode(1, os.O_BINARY)
args = sys.argv[1:]
settings = json.loads(args[args.index("--settings") + 1])
assert any(os.path.samefile(p, os.getcwd()) for p in settings["trustedWorkspaces"])

def send(text):
    os.write(1, text.encode("utf-8"))

def receive(marker):
    data = b""
    while marker not in data:
        chunk = os.read(0, 1)
        if not chunk:
            raise RuntimeError("input closed")
        data += chunk
    return data

rule = "─" * 40
send("\x1b[2J\x1b[H" + "\r\n".join(["Antigravity CLI", rule, ">", rule, "? for shortcuts"]))
receive(b"/usage")
receive(b"\r")
send("\x1b[2J\x1b[H> /usage\r\n" + PANEL)
receive(b"\x1b")
time.sleep(60)
""".replace("PANEL", json.dumps(_USAGE_PANEL)),
        encoding="utf-8",
    )
    wrapper = tmp_path / "fake-agy.cmd"
    wrapper.write_text(f'@"{sys.executable}" -X utf8 -u "{fake}" %*\r\n', encoding="utf-8")
    adapter = AntigravityAdapter()
    monkeypatch.setattr(adapter, "executable_path", lambda: str(wrapper))
    query = adapter.usage_query("gemini-3.8-flash")
    assert query is not None
    now = datetime.now(UTC)
    reset = await run_usage_query(query, now)
    expected = now + timedelta(days=1, hours=2, minutes=3)
    assert reset is not None and abs(reset - expected) < timedelta(minutes=1)
