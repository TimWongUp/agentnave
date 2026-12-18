from pathlib import Path

import pytest

from agentnave import bot_projects
from agentnave.bot_memory import recall_memories
from agentnave.bots import BotConfig
from agentnave.transport.sections import MemoryProposal


def test_project_conflict_not_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bot = BotConfig(id="writer", description="writer", dir=str(tmp_path / "home"))
    bot.local_dir().mkdir(parents=True)
    project = bot_projects.ProjectScope(
        bot_projects.project_key("identity"), "identity", str(tmp_path)
    )

    def conflict(*args: object) -> bool:
        return False

    monkeypatch.setattr(bot_projects, "_write_if_unchanged", conflict)
    result = bot_projects.apply_project_observations(
        bot,
        project,
        [MemoryProposal("log", "write", "example")],
        source="task:test",
        data_root=tmp_path,
    )
    assert result.conflicts and result.written == 0


def test_scoped_recall_source_weight_and_hardlinks(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True)
    (home / "methods.md").write_bytes(
        "\ufeff---\n- Rust hidden\n...\n- Rust method [2025-01-01]\n".encode()
    )
    (home / "logs/2026-01.md").write_bytes(b"- [2026-01-01] [f-00000001] Rust legacy\n")
    general = tmp_path / "general"
    general.mkdir()
    (general / "work.md").write_bytes(b"- Rust natural\n")
    assert [row["scope"] for row in recall_memories(home, general, "rust", scoped=True)] == [
        "method",
        "general",
        "legacy",
    ]
    (tmp_path / "linked.md").hardlink_to(home / "methods.md")
    assert not recall_memories(home, None, "rust", scoped=True, page="methods.md")
