"""provider_options.fast: one name for Claude's fast mode and Codex's Fast tier (ADR-0171)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from agentnave import claude_tui
from agentnave.adapters import codex, codex_models, get_adapter
from agentnave.adapters.claude import ClaudeAdapter
from agentnave.adapters.codex import CodexAdapter
from agentnave.bots import BotConfig
from agentnave.dream import _validate_dream_seat  # pyright: ignore[reportPrivateUsage]
from agentnave.members import (
    AdapterOptionsError,
    apply_seat,
    fast_refusal,
    validate_provider_options,
)
from agentnave.models import InvocationRequest, ProviderOption
from agentnave.orchestration_roles import CustomSeat, ProviderName, ReviewSeat
from agentnave.store import TaskRecord

FAST_TIER = {"id": "priority", "name": "Fast", "description": "1.5x speed"}


@pytest.fixture(autouse=True)
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(codex, "_DESKTOP_CODEX_PATHS", ())
    monkeypatch.setattr(codex, "_WINDOWS_DESKTOP_CODEX_PATHS", ())
    (tmp_path / "data").mkdir()
    (tmp_path / "codex-home").mkdir()


def _catalog(tmp_path: Path) -> None:
    (tmp_path / "codex-home" / "models_cache.json").write_text(
        json.dumps(
            {
                "models": [
                    {"slug": "gpt-fast", "service_tiers": [FAST_TIER]},
                    {"slug": "gpt-ultra", "service_tiers": [{"id": "ultrafast"}]},
                    {"slug": "gateway/plain", "service_tiers": []},
                    {"slug": "gpt-old"},
                ]
            }
        ),
        encoding="utf-8",
    )


def _request(
    tmp_path: Path, provider: ProviderName, session_id: str | None = None, **options: ProviderOption
) -> InvocationRequest:
    return InvocationRequest(
        provider, "do the task", tmp_path, session_id=session_id, provider_options=options
    )


def _turn(tmp_path: Path, session_id: str | None = None, **options: ProviderOption):
    prepared = CodexAdapter().prepare(
        _request(tmp_path, "codex", session_id, model="gpt-fast", **options)
    )
    assert prepared.stdin is not None
    flags = [
        value
        for flag, value in zip(prepared.argv, prepared.argv[1:], strict=False)
        if flag == "--turn-option"
    ]
    return cast(dict[str, object], json.loads(prepared.stdin)), flags


@pytest.mark.parametrize("session_id", [None, "0199a213-81c0-7800-8aa1-bbab2a035a53"])
def test_codex_names_the_tier_for_this_turn_only(tmp_path: Path, session_id: str | None) -> None:
    plain, plain_flags = _turn(tmp_path, session_id)
    assert set(plain) == {"session_id", "cwd", "prompt", "model", "effort"}
    assert plain_flags == ["model"]
    for fast, tier in ((True, "priority"), (False, "default")):
        turn, flags = _turn(tmp_path, session_id, fast=fast)
        assert turn == {**plain, "serviceTierForTurn": tier}
        assert flags == ["model", "serviceTierForTurn"]


@pytest.mark.claude_tui
@pytest.mark.parametrize("session_id", [None, "session-1"])
def test_claude_passes_fast_to_its_session_settings(tmp_path: Path, session_id: str | None) -> None:
    def argv(**options: ProviderOption) -> tuple[str, ...]:
        request = _request(tmp_path, "claude", session_id, model="claude-opus-5-5", **options)
        return ClaudeAdapter().prepare(request).argv

    plain = argv()
    assert "--fast" not in plain
    split = plain.index("--")
    assert argv(fast=True) == (*plain[:split], "--fast", "on", *plain[split:])
    assert argv(fast=False) == (*plain[:split], "--fast", "off", *plain[split:])


def test_claude_settings_name_fast_mode_only_when_asked(tmp_path: Path) -> None:
    plain = claude_tui.write_settings(tmp_path).read_bytes()
    assert claude_tui.write_settings(tmp_path, fast=None).read_bytes() == plain
    assert "fastMode" not in json.loads(plain)
    for fast in (True, False):
        written = json.loads(claude_tui.write_settings(tmp_path, fast=fast).read_bytes())
        assert written == {**json.loads(plain), "fastMode": fast}


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("claude", "claude-fable-5-2"),
        ("claude", "claude-opus-5-5"),
        ("claude", "claude-opus-5-5[1m]"),
        ("claude", "claude-opus-5"),
        ("codex", "gpt-fast"),
        ("codex", "codex/gpt-fast"),
    ],
)
def test_supported_models_take_fast(tmp_path: Path, provider: ProviderName, model: str) -> None:
    _catalog(tmp_path)
    for fast in (True, False):
        validate_provider_options(_request(tmp_path, provider, model=model, fast=fast))


@pytest.mark.parametrize(
    ("provider", "model", "message"),
    [
        ("claude", "claude-opus-5-6", "claude-opus-5-6.*no fast mode"),
        ("claude", "opus", "opus.*no fast mode"),
        ("claude", "sonnet", "sonnet.*no fast mode"),
        ("codex", "gpt-ultra", "gpt-ultra.*no Fast tier"),
        ("codex", "gpt-old", "gpt-old.*no Fast tier"),
        ("codex", "gateway/plain", "gateway/plain.*no Fast tier"),
        ("codex", "gpt-unlisted", "gpt-unlisted.*no Fast tier"),
    ],
)
def test_unsupported_models_are_refused_by_name(
    tmp_path: Path, provider: ProviderName, model: str, message: str
) -> None:
    _catalog(tmp_path)
    with pytest.raises(AdapterOptionsError, match=message):
        validate_provider_options(_request(tmp_path, provider, model=model, fast=True))
    # Turning it off asks nothing of the model.
    validate_provider_options(_request(tmp_path, provider, model=model, fast=False))


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_fast_needs_a_named_model_and_a_boolean(tmp_path: Path, provider: ProviderName) -> None:
    _catalog(tmp_path)
    with pytest.raises(AdapterOptionsError, match="provider_options.model"):
        validate_provider_options(_request(tmp_path, provider, fast=True))
    with pytest.raises(AdapterOptionsError, match="fast must be true or false"):
        validate_provider_options(_request(tmp_path, provider, model="gpt-fast", fast="on"))


def test_an_unreadable_codex_catalog_refuses_fast(tmp_path: Path) -> None:
    with pytest.raises(AdapterOptionsError, match="model list could not be read"):
        validate_provider_options(_request(tmp_path, "codex", model="gpt-fast", fast=True))
    validate_provider_options(_request(tmp_path, "codex", model="gpt-fast"))


@pytest.mark.parametrize("damaged", [b"\xff\xfe not text", b"{", b"[]", b'{"models": null}'])
def test_a_damaged_codex_catalog_refuses_fast_instead_of_raising(
    tmp_path: Path, damaged: bytes
) -> None:
    (tmp_path / "codex-home" / "models_cache.json").write_bytes(damaged)
    refusal = fast_refusal("codex", None, "gpt-fast", tmp_path)
    assert refusal is not None and "could not be read" in refusal
    assert codex_models.listed_models(tmp_path / "codex-home") is None


def test_a_named_codex_account_is_judged_by_its_own_catalog(tmp_path: Path) -> None:
    _catalog(tmp_path)
    own = tmp_path / "work-codex"
    own.mkdir()
    (tmp_path / "data" / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "codex",
                        "label": "Work",
                        "dir": str(own),
                        "managed": True,
                        "kind": "clean",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert fast_refusal("codex", None, "gpt-fast", tmp_path) is None
    unread = fast_refusal("codex", "work", "gpt-fast", tmp_path)
    assert unread is not None and str(own) in unread
    (own / "models_cache.json").write_text(
        json.dumps({"models": [{"slug": "gpt-work", "service_tiers": [FAST_TIER]}]}),
        encoding="utf-8",
    )
    assert fast_refusal("codex", "work", "gpt-work", tmp_path) is None
    assert fast_refusal("codex", "work", "gpt-fast", tmp_path) is not None
    assert fast_refusal("codex", "gone", "gpt-fast", tmp_path) is not None


def test_a_claude_alias_is_fast_once_the_app_published_it(tmp_path: Path) -> None:
    assert fast_refusal("claude", None, "fable", tmp_path) is not None
    (tmp_path / "data" / "cli-defaults.json").write_text(
        json.dumps(
            {"version": 1, "clis": {"claude": {"model": "opus", "fast": ["fable", "best[1m]"]}}}
        ),
        encoding="utf-8",
    )
    assert fast_refusal("claude", None, "fable", tmp_path) is None
    assert fast_refusal("claude", None, "fable[1m]", tmp_path) is None
    # Claude's picker may list only the long-context name, which says nothing about the bare one.
    assert fast_refusal("claude", None, "best[1m]", tmp_path) is None
    assert fast_refusal("claude", None, "best", tmp_path) is not None
    assert fast_refusal("claude", None, "opus", tmp_path) is not None


@pytest.mark.parametrize("provider", ["codebuddy", "grok", "antigravity", "pi"])
def test_other_clis_have_no_fast_option(tmp_path: Path, provider: ProviderName) -> None:
    with pytest.raises(AdapterOptionsError, match="fast"):
        validate_provider_options(_request(tmp_path, provider, model="any", fast=True))
    assert fast_refusal(provider, None, "claude-opus-5-5", tmp_path) is not None
    assert "fast" not in get_adapter(provider).options_description


def test_a_seat_saves_fast_only_when_on_and_gives_it_with_its_own_model() -> None:
    off = ReviewSeat(provider="claude", model="claude-opus-5-5")
    assert "fast" not in off.model_dump()
    assert apply_seat(off, "claude", {})[0] == {"model": "claude-opus-5-5"}
    on = ReviewSeat(provider="claude", model="claude-opus-5-5", fast=True)
    assert on.model_dump()["fast"] is True and on.alone().fast
    assert apply_seat(on, "claude", {}) == (
        {"model": "claude-opus-5-5", "fast": True},
        ["model", "fast"],
    )
    # The caller's word wins, and another model does not take the seat's setting along.
    assert apply_seat(on, "claude", {"fast": False})[0]["fast"] is False
    assert "fast" not in apply_seat(on, "claude", {"model": "sonnet"})[0]


def test_a_dream_on_a_fast_seat_does_not_run_fast(tmp_path: Path) -> None:
    (tmp_path / "data" / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "enabled_roles": ["explorer"],
                "seats": [
                    {
                        "id": "explorer-easy",
                        "kind": "explorer",
                        "role": "通用探索",
                        "description": "找资料",
                        "access": "read",
                        "difficulty": "easy",
                        "provider": "claude",
                        "model": "claude-opus-5-5",
                        "fast": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    seat = _validate_dream_seat("explorer-easy")
    assert apply_seat(seat, "claude", {})[0] == {"model": "claude-opus-5-5"}


def test_every_seat_kind_keeps_its_fast_setting() -> None:
    fields = {"provider": "codex", "model": "gpt-fast", "fast": True}
    fallback = {"provider": "claude", "model": "claude-opus-5", "fast": True}
    custom = CustomSeat.model_validate(
        {
            "id": "worker-hard",
            "kind": "worker",
            "role": "执行",
            "description": "写代码",
            "access": "write",
            "difficulty": "hard",
            **fields,
            "fallbacks": [fallback],
        }
    )
    bot = BotConfig.model_validate(
        {"id": "cutter", "description": "剪辑", **fields, "fallbacks": [fallback]}
    )
    for seat in (custom.review_seat(), bot.seat()):
        assert seat is not None and seat.fast and seat.fallbacks[0].fast
    plain = BotConfig.model_validate({"id": "cutter", "description": "剪辑"})
    assert "fast" not in plain.model_dump()


def test_an_older_task_record_reads_without_fast_and_saves_none() -> None:
    record = TaskRecord(id="1", provider="codex", model="m", cwd="/", prompt="p", time="t")
    assert record.fast is None and "fast" not in record.model_dump()
    assert TaskRecord.model_validate({**record.model_dump(), "fast": True}).fast is True
