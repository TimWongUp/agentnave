from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from agentnave import mcp_runtime
from agentnave.bots import build_bot_context
from agentnave.library import (
    LibraryConfigError,
    LibraryFile,
    LibraryKeysFile,
    LibraryProposal,
    create_proposal,
    library_snapshot_for_agent,
)
from agentnave.mcp_server import mcp
from agentnave.models import Host

FIXTURES = Path(__file__).parent / "fixtures" / "app-files" / "library"


@pytest.mark.parametrize("name", ["valid-library.json", "valid-empty-library.json"])
def test_valid_library_fixtures(name: str) -> None:
    assert LibraryFile.model_validate_json((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "name",
    [
        "invalid-duplicate-skill-path.json",
        "invalid-reserved-mcp.json",
        "invalid-self-mcp.json",
        "invalid-self-mcp-args.json",
        "invalid-secret-overlap.json",
        "invalid-unknown-bot-mcp-map.json",
    ],
)
def test_invalid_library_fixtures(name: str) -> None:
    with pytest.raises(ValueError):
        LibraryFile.model_validate_json((FIXTURES / name).read_text(encoding="utf-8"))


def test_proposal_structural_uniqueness_and_empty_assignment() -> None:
    base: dict[str, Any] = {
        "version": 1,
        "id": "prop-0123456789abcdef",
        "created_at": "2026-12-20T00:00:00Z",
        "source_host": "codex",
        "summary": "change",
        "base_sha256": "",
        "skills": [],
        "mcps": [],
        "bot_assignments": [],
    }
    with pytest.raises(ValueError):
        LibraryProposal.model_validate({**base, "bot_assignments": [{"bot": "alpha"}]})


def test_keys_and_proposal_fixtures() -> None:
    assert LibraryKeysFile.model_validate_json(
        (FIXTURES / "valid-library-keys.json").read_text(encoding="utf-8")
    )
    for name in ("valid-proposal.json", "valid-new-bot-proposal.json"):
        assert LibraryProposal.model_validate_json((FIXTURES / name).read_text(encoding="utf-8"))
    with pytest.raises(ValueError):
        LibraryProposal.model_validate_json(
            (FIXTURES / "invalid-empty-proposal.json").read_text(encoding="utf-8")
        )
    with pytest.raises(ValueError):
        LibraryProposal.model_validate_json(
            (FIXTURES / "invalid-new-bot-id-proposal.json").read_text(encoding="utf-8")
        )


def test_snapshot_never_contains_secret(tmp_path: Path) -> None:
    (tmp_path / "library.json").write_text(
        json.dumps(
            {
                "version": 1,
                "skills": [],
                "mcps": [
                    {"id": "mcp", "name": "MCP", "command": "node", "secret_env_keys": ["TOKEN"]}
                ],
                "bot_mcps": {},
            }
        )
    )
    (tmp_path / "library-keys.json").write_text(
        json.dumps({"version": 1, "mcps": {"mcp": {"TOKEN": "super-secret"}}})
    )
    snapshot = library_snapshot_for_agent(tmp_path)
    assert "super-secret" not in json.dumps(snapshot)
    assert snapshot["mcps"][0]["configured_secret_keys"] == ["TOKEN"]


def test_snapshot_passes_the_app_inventory_through(tmp_path: Path) -> None:
    assert library_snapshot_for_agent(tmp_path)["inventory"] is None
    listed: dict[str, object] = {
        "version": 1,
        "skills": [],
        "mcps": [],
        "specialists": [],
        "failures": [],
    }
    listed["skills"] = [{"name": "notes", "versions": []}]
    listed["failures"] = ["accounts: unreadable"]
    path = tmp_path / "library-inventory.json"
    path.write_text(json.dumps(listed))
    # Only where the list is and what it holds: the list runs to tens of KB.
    assert library_snapshot_for_agent(tmp_path)["inventory"] == {
        "path": str(path),
        "generated_at": None,
        "specialists": 0,
        "skills": 1,
        "mcps": 0,
        "failures": ["accounts: unreadable"],
    }
    path.write_text(json.dumps({"version": 2}))
    assert "error" in library_snapshot_for_agent(tmp_path)["inventory"]


def test_atomic_proposal_and_base_hash(tmp_path: Path) -> None:
    raw = b'{"version":1,"skills":[],"mcps":[],"bot_mcps":{}}\n'
    (tmp_path / "library.json").write_bytes(raw)
    receipt = create_proposal(
        tmp_path,
        source_host="codex",
        summary="Add a local MCP",
        mcps=[{"id": "mcp", "name": "MCP", "command": "node"}],
    )
    path = tmp_path / "library-proposals" / f"{receipt['id']}.json"
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8"))["base_sha256"]
    assert not list((tmp_path / "library-proposals").glob("*.tmp"))


def test_config_error_does_not_echo_secret(tmp_path: Path) -> None:
    secret = "top-secret-value"
    (tmp_path / "library-keys.json").write_text(
        json.dumps({"version": 1, "mcps": {"mcp": {"TOKEN": secret, "BAD": "\u0000"}}})
    )
    with pytest.raises(LibraryConfigError) as error:
        from agentnave.library import load_library_keys

        load_library_keys(tmp_path)
    assert secret not in str(error.value)


def _new_bot(**changes: Any) -> dict[str, Any]:
    return {
        "id": "video-maker",
        "name": "视频制作师",
        "description": "做宣传片",
        "persona": "先交脚本",
        "provider": "claude",
        "account": "a1",
        "model": "opus",
        "effort": "high",
        **changes,
    }


def test_proposal_creates_a_specialist_with_its_skills(tmp_path: Path) -> None:
    account = {"id": "a1", "provider": "claude", "label": "A", "dir": "/a", "managed": True}
    (tmp_path / "accounts.json").write_text(json.dumps({"version": 1, "accounts": [account]}))
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {"codex": {"models": {"o3": {}}, "allowed_models": ["o3"]}},
                "modes": {},
            }
        )
    )

    def propose(*bots: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return create_proposal(
            tmp_path, source_host="claude", summary="New specialist", new_bots=bots, **extra
        )

    receipt = propose(
        _new_bot(),
        skills=[{"id": "cut", "name": "Cut", "root": "/skills", "path": "cut/SKILL.md"}],
        bot_assignments=[{"bot": "video-maker", "add_skills": ["cut"]}],
    )
    saved = json.loads(
        (tmp_path / "library-proposals" / f"{receipt['id']}.json").read_text(encoding="utf-8")
    )
    assert saved["new_bots"][0]["account"] == "a1"
    assert "fast" not in saved["new_bots"][0]

    fast_receipt = propose(_new_bot(id="fast-maker", fast=True))
    fast_saved = json.loads(
        (tmp_path / "library-proposals" / f"{fast_receipt['id']}.json").read_text(encoding="utf-8")
    )
    assert fast_saved["new_bots"][0]["fast"] is True

    # An App without new_bots refuses unknown fields, so a proposal without one leaves it out.
    plain = create_proposal(
        tmp_path,
        source_host="claude",
        summary="MCP",
        mcps=[{"id": "mcp", "name": "MCP", "command": "node"}],
    )
    assert "new_bots" not in json.loads(
        (tmp_path / "library-proposals" / f"{plain['id']}.json").read_text(encoding="utf-8")
    )

    for bad, reason in [
        (_new_bot(account="gone"), "not registered"),
        (_new_bot(fallbacks=[{"provider": "codex", "model": "o4"}]), "not allowed"),
        (_new_bot(id="steward"), "Invalid proposal"),
        (_new_bot(id="视频"), "Invalid proposal"),
        (_new_bot(fallbacks=[{"provider": "claude", "account": "a1", "model": "opus"}]), "Invalid"),
    ]:
        with pytest.raises(LibraryConfigError, match=reason):
            propose(bad)

    bots: dict[str, Any] = {"id": "video-maker", "description": "taken"}
    (tmp_path / "bots.json").write_text(json.dumps({"version": 3, "root": "/bots", "bots": [bots]}))
    with pytest.raises(LibraryConfigError, match="already taken"):
        propose(_new_bot())
    (tmp_path / "bots.json").write_text(
        json.dumps({"version": 2, "bots": [{**bots, "id": "other"}]})
    )
    with pytest.raises(LibraryConfigError, match="older format"):
        propose(_new_bot())


@pytest.mark.asyncio
async def test_specialist_library_mcp_list_and_propose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    (tmp_path / "settings.json").write_text('{"version":1,"extensions":{"specialists":true}}')
    async with Client(mcp) as client:
        tools = await client.list_tools()
        tool = next(t for t in tools.tools if t.name == "specialist_library")
        guidance = " ".join((tool.description or "").split())
        assert "Ask once only if the duty is unclear" in guidance
        assert "first usable combination" in guidance
        assert "specialist_accounts" in guidance
        assert "first task-capable account" in guidance
        assert "user pick, task default" in guidance
        assert "other mode default on that CLI, first selectable_models key" in guidance
        assert "members.default and provider_details.selectable_models" in guidance
        assert "Approve & apply" in guidance
        listed = await client.call_tool("specialist_library", {"action": "list"})
        assert listed.structured_content.get("skills", []) == []
        proposed = await client.call_tool(
            "specialist_library",
            {
                "action": "propose",
                "summary": "Add MCP",
                "mcps": [{"id": "mcp", "name": "MCP", "command": "node"}],
            },
        )
        assert proposed.structured_content["status"] == "pending_confirmation"


def test_skill_frontmatter_summary_is_concise(tmp_path: Path) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_text("---\nname: Demo\ndescription: Short summary\n---\nSECRET BODY\n")
    from agentnave.bots import BotConfig, ResolvedBotSkill

    bot = BotConfig(id="demo", description="Demo")
    context = build_bot_context(
        bot,
        resolved_skills=[ResolvedBotSkill(str(tmp_path), "SKILL.md", str(skill))],
    )
    assert "Demo: Short summary" in context
    assert "SECRET BODY" not in context


def test_self_invocation_rejects_paths_with_spaces() -> None:
    from pydantic import ValidationError

    from agentnave.library import LibraryMcp

    for cmd, args in [
        (r"C:\Program Files\AgentNave\agentnave.exe", []),
        ("/Applications/My Tools/agentnave-mcp", []),
        ("uv", ["run", "/usr/local/bin/agentnave-mcp"]),
        ("uv run", ["agentnave"]),
        ("uv", ["run", "--quiet", "agentnave"]),
        ("python3", ["-magentnave.mcp_bridge"]),
        ("python3", ["-Im", "agentnave.mcp_bridge"]),
        ("python3", ["--module=agentnave"]),
    ]:
        with pytest.raises(ValidationError):
            LibraryMcp(id="bad", name="Bad", command=cmd, args=args)
