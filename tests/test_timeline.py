from pathlib import Path

import pytest

from agentnave.adapters import get_adapter
from agentnave.json_text import json_text
from agentnave.timeline import Task, Update, public_text, safe_prefix

GOLDEN = Path(__file__).parent / "fixtures/app-files/timeline/valid-v1.jsonl"


def golden() -> bytes:
    task = Task("c123", "t456", "codex", 2)
    updates = [
        Update("thinking", "thought", "start", "running", {"text": "private"}),
        Update("thinking", "thought", "finish", "succeeded", {"duration_ms": 21}),
        Update("tool", "a", "start", "running", {"name": "shell", "category": "command"}),
        Update("tool", "b", "start", "running", {"name": "shell", "category": "command"}),
        Update("tool", "b", "finish", "failed", {"exit_code": 1, "stdout": "private"}),
        Update("tool", "a", "finish", "succeeded", {"exit_code": 0}),
        Update("assistant", "m", "append", "running", {"text": "你好"}),
        Update("assistant", "m", "finish", "succeeded", {"text": "你好，世界"}),
        Update("gap", data={"reason": "truncated"}),
        Update("phase", op="finish", data={"phase": "finished"}),
    ]
    lines: list[str] = []
    for seq, update in enumerate(updates, 1):
        event = task.event(seq, update)
        event["at"] = f"2026-12-24T00:00:{seq:02}.000+00:00"
        lines.append(json_text(event) + "\n")
    return "".join(lines).encode()


def test_v1_golden() -> None:
    assert GOLDEN.read_bytes().replace(b"\r\n", b"\n") == golden()
    assert b"private" not in golden()


def test_only_kind_specific_public_fields_survive() -> None:
    task = Task("c", "t", "pi")
    secret = "token-never-copy"
    unsafe: dict[str, object] = {
        key: secret for key in ("env", "args", "stdout", "text", "reasoning", "input", "tool_input")
    }
    for kind in ("tool", "thinking", "phase", "usage", "error", "file", "plan", "gap"):
        assert secret not in json_text(task.event(1, Update(kind, secret, data=unsafe)))
    event = task.event(
        1, Update("assistant", data={"text": f"{secret}\nHOME=/private\nsecret=hidden"}), (secret,)
    )
    assert event["data"] == {"text": "****\n****\n****"}
    for path in ("../private", "/private", "C:\\private", "x/../private"):
        assert not task.event(1, Update("file", data={"path": path}))["data"]
    assert task.event(1, Update("usage", data={"total_tokens": True}))["data"] == {}
    with pytest.raises(KeyError):
        task.event(1, Update("raw"))


@pytest.mark.parametrize(
    "name,event,op",
    [
        ("grok", {"type": "text", "data": "public"}, "append"),
        ("zcode", {"type": "text", "text": "public"}, "append"),
        ("deepseek", {"type": "text", "text": "public"}, "finish"),
        (
            "codebuddy",
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "public"}]}},
            "finish",
        ),
    ],
)
def test_generic_observations(name: str, event: dict[str, object], op: str) -> None:
    adapter = get_adapter(name)
    [update] = adapter.timeline(event, adapter.activity(event))
    assert (update.kind, update.op, update.data["text"]) == ("assistant", op, "public")


def test_public_headings_and_sensitive_assignments() -> None:
    headings = (
        "NOTE: ok\nTODO: check\nPR: #753\nURL: https://example.org\nERROR: none\nQ: x\nA: y\nX=1"
    )
    raw = headings + "\nHOME=/private\nAPI_KEY=x\nsecret: hidden\nAuthorization: Bearer abcdefgh"
    event = Task("c", "t", "pi").event(1, Update("assistant", data={"text": raw}))
    assert event["data"]["text"] == headings + "\n****" * 4


def test_redaction_at_every_possible_stream_boundary() -> None:
    secrets = ("sec:sec:12345678", "line one\nline two")
    for message in (
        "Use Bearer abcdefgh12345\nDone reading files.",
        "prefix sec:sec:12345678 done",
        "prefix line one\nline two done",
        "https://admin:super$secret@example.com ok",
        "password:\nabcdef\nstep",
        "LONG_ENV_VAR_NAME = secret\n后续正文",
        "prefix -----BEGIN RSA PRIVATE KEY-----\nabc\ndef\n-----END RSA PRIVATE KEY-----\nOK",
    ):
        expected = public_text(message, secrets)
        for index in range(1, len(message)):
            cut = safe_prefix(message[:index], secrets)
            assert (
                public_text(message[:cut], secrets) + public_text(message[cut:], secrets)
                == expected
            )


def test_no_name_based_pairing() -> None:
    adapter = get_adapter("zcode")
    task = Task("c", "t", "zcode")
    ids: set[str] = set()
    for seq, status in enumerate(["running", "running", "result", "batch"], 1):
        event: dict[str, object] = {"type": "tool", "name": "read", "status": status}
        [update] = adapter.timeline(event, adapter.activity(event))
        ids.add(task.event(seq, update)["item_id"])
    assert len(ids) == 4
