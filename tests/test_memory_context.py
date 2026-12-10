from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from agentnave.conversations import Conversations
from agentnave.core import InvocationManager
from agentnave.host import Host
from agentnave.memory import read_l0, reads_memory

CLAUDE = Host("claude", "env")


@pytest.fixture
def data(tmp_path: Path) -> Path:
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    accounts: list[dict[str, object]] = [
        {"id": "clean", "provider": "claude", "label": "c", "dir": str(tmp_path / "c")},
        {"id": "plain", "provider": "claude", "label": "p", "dir": str(tmp_path / "p")},
    ]
    for account in accounts:
        account["managed"] = True
    accounts[0]["kind"] = "clean"
    (root / "accounts.json").write_text(
        json.dumps({"version": 1, "accounts": accounts}), encoding="utf-8"
    )
    (root / "settings.json").write_text(
        json.dumps({"version": 1, "memory": {"apps": {"claude": True, "codex": False}}}),
        encoding="utf-8",
    )
    return root


def test_only_clean_accounts_behind_a_switched_on_host_read_memory(data: Path) -> None:
    def reads(host: Host, account: str | None, bot: bool | None = None) -> bool:
        return reads_memory(host, provider="claude", account=account, bot_memory=bot)

    assert reads(CLAUDE, "clean") and reads(CLAUDE, "clean", True)
    assert not reads(CLAUDE, "plain") and not reads(CLAUDE, None)
    assert not reads(CLAUDE, "clean", False)  # the Bot's own switch is off
    assert not reads(Host("codex", "env"), "clean")  # host switch off
    assert not reads(Host("grok", "env"), "clean")  # a host the App never named reads as off
    assert reads(Host(app_id="claude"), "clean")


def test_the_apps_own_server_follows_the_bots_switch(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_TRAY_PRIVATE_CLIENT", "1")
    off_host = Host("codex", "env")
    assert reads_memory(off_host, provider="claude", account="clean", bot_memory=True)
    assert not reads_memory(off_host, provider="claude", account="clean", bot_memory=None)
    assert not reads_memory(off_host, provider="claude", account="plain", bot_memory=True)


def test_store_attaches_the_apps_l0_file(data: Path) -> None:
    assert read_l0(data) is None
    (data / "memory-l0.md").write_text("  \n", encoding="utf-8")
    assert read_l0(data) is None
    (data / "memory-l0.md").write_text("- 称呼用户 Tim\n", encoding="utf-8")
    store = Conversations(InvocationManager(), data, host=CLAUDE)
    assert store.memory_context("claude", "clean", None) == "- 称呼用户 Tim"
    assert store.memory_context("claude", "plain", None) is None
    (data / "settings.json").write_text('{"version": 1, "memory": []}', encoding="utf-8")
    assert store.memory_context("claude", "clean", None) is None  # broken section reads as off
