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


@pytest.mark.parametrize(
    "parts",
    [
        ('{\n  "password":\n', '    "s3cr3t123"\n}'),
        ('"api_key":\n', "  sk_custom_12345\n"),
        ('{\\"token\\":\n', '\\"s3cr3t123\\"}'),
        ("password\n", ": s3cr3t\nok"),
        ("password\n", "= s3cr3t\nok"),
        ("password\n", '    : "s3cr3t"\nok'),
        ("'secret'\n", " : abc123\nok"),
        ("Authorization: Bearer\n", "abcd12\nDone"),
        ("Authorization: Basic\r\n", "abcd12\r\nDone"),
        ('"Authorization":\nBearer\n', "abcd12\nDone"),
        ('"Authorization":\n', "Bearer\nabcd12\nDone"),
        ('"password":\n', '    "correct horse battery staple"\nDone'),
    ],
)
def test_multiline_assignments_are_safe_at_every_flush(parts: tuple[str, str]) -> None:
    raw = "".join(parts)
    expected = public_text(raw, ())
    assert "****" in expected
    # A subsequent flush can move a candidate boundary more than once. Check both
    # an isolated split and the actual retained suffix over many consecutive splits.
    pending = committed = ""
    for index, char in enumerate(raw, 1):
        cut = safe_prefix(raw[:index], ())
        assert public_text(raw[:cut], ()) + public_text(raw[cut:], ()) == expected
        pending += char
        cut = safe_prefix(pending, ())
        committed += public_text(pending[:cut], ())
        pending = pending[cut:]
        assert expected.startswith(committed)
    assert committed + public_text(pending, ()) == expected


def test_codebuddy_selects_the_last_text_even_when_it_is_an_earlier_suffix() -> None:
    adapter = get_adapter("codebuddy")
    blocks = [{"type": "text", "text": s} for s in ("first and last", "last")]
    event: dict[str, object] = {"type": "assistant", "message": {"content": blocks}}
    [update] = adapter.timeline(event, adapter.activity(event))
    assert update.data["text"] == "last"


def test_complete_uppercase_words_are_not_pending_assignments() -> None:
    assert safe_prefix("OK " * 1000, ()) == 999 * 3


def test_no_name_based_pairing() -> None:
    adapter = get_adapter("zcode")
    task = Task("c", "t", "zcode")
    ids: set[str] = set()
    for seq, status in enumerate(["running", "running", "result", "batch"], 1):
        event: dict[str, object] = {"type": "tool", "name": "read", "status": status}
        [update] = adapter.timeline(event, adapter.activity(event))
        ids.add(task.event(seq, update)["item_id"])
    assert len(ids) == 4


@pytest.mark.parametrize(
    ("name", "field"),
    [("deepseek", "text"), ("grok", "data"), ("zcode", "text")],
)
def test_long_message_keeps_full_text_so_credentials_crossing_cut_are_masked(
    name: str, field: str
) -> None:
    adapter = get_adapter(name)
    task = Task("c", "t", name)
    # Place a credential assignment right across the 1000-character preview cut from the end:
    # if timeline() only saw brief(..., 1000), the key prefix would be cut off and the secret
    # tail would leak into the office timeline.
    secret_tail = "supersecretvalue987654321"
    raw = "prefix " * 50 + f"\nAPI_KEY={secret_tail}\n" + "x" * 990
    event: dict[str, object] = {"type": "text", field: raw}
    [update] = adapter.timeline(event, adapter.activity(event))
    assert update.data["text"] == raw
    recorded = str(task.event(1, update)["data"]["text"])
    assert secret_tail not in recorded
    assert recorded.startswith("prefix ") and recorded.endswith("x" * 990)
