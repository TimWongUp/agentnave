"""Regression and real STDIO verification for four-mode MCP list_members (ADR-0174)."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast, get_args

import pytest
from fake_cli import write_fake_cli
from mcp import Client, StdioServerParameters
from mcp_types import TextContent

from agentnave import (
    account_limits,
    adapters,
    mcp_history,
    mcp_runtime,
    mcp_server,
    members,
    provider_health,
    seat_fallbacks,
)
from agentnave.host import Host
from agentnave.orchestration_roles import ProviderName


def _data(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return cast(dict[str, Any], value)


def _patch_installed(monkeypatch: pytest.MonkeyPatch, installed_names: set[str]) -> None:
    orig = adapters.get_adapter

    class _Wrapped:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

        def is_installed(self) -> bool:
            return getattr(self._inner, "name", "") in installed_names

    def _get(provider: str) -> object:
        return _Wrapped(orig(provider))

    monkeypatch.setattr(members, "get_adapter", _get)


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_provider_query_literal_matches_provider_names_plus_all() -> None:
    assert set(get_args(mcp_history.ProviderQuery.__value__)) == set(
        get_args(ProviderName.__value__)
    ) | {"all"}


@pytest.mark.asyncio
async def test_overview_provider_availability_filtering_and_compact_seats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    _patch_installed(monkeypatch, {"claude", "codex", "grok", "pi", "codebuddy"})

    _write_json(
        root / "members.json",
        {
            "version": 1,
            "clis": {
                "claude": {"models": {"c1": {"efforts": ["low", "high"]}}},
                "codex": {"models": {"x1": {"efforts": ["high"]}}},
                "grok": {"models": {"g1": {}}},
                "pi": {"models": {"p1": {}}},
                "codebuddy": {"models": {"cb1": {}}},
                "deepseek": {"models": {"d1": {}}},  # uninstalled
            },
            "modes": {
                "task": {
                    "claude": {"models": ["c1"], "default": "c1"},
                    "codex": {"models": ["x1"], "default": "x1"},
                    "pi": {"models": [], "default": "p1"},  # any_model wildcard
                    "codebuddy": {"models": ["cb1"], "default": "cb1"},
                    "deepseek": {"models": ["d1"], "default": "d1"},
                },
                "discussion": {
                    "claude": {"models": ["c1"], "default": "c1"},
                    "codex": {"models": ["x1"], "default": "x1"},
                    "grok": {"models": ["g1"], "default": "g1"},  # discussion-only
                    "pi": {"models": [], "default": "p1"},
                    "codebuddy": {"models": ["cb1"], "default": "cb1"},
                    "deepseek": {"models": ["d1"], "default": "d1"},
                },
            },
        },
    )
    _write_json(root / "orchestration.json", {"version": 1, "preset": "off"})
    _write_json(root / "settings.json", {"version": 1, "account_concurrency": {"codebuddy": 1}})
    # Freeze codex globally; freeze only p1 (not whole pi) on wildcard pi.
    future = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0).isoformat()
    provider_health.freeze(root, "codex", datetime.fromisoformat(future))
    provider_health.freeze(root, "pi", datetime.fromisoformat(future), model="p1")
    # Fill codebuddy concurrency slot so codebuddy is currently unavailable.
    claim = account_limits.acquire_slot("codebuddy", None)
    try:
        async with Client(mcp_server.mcp) as client:
            res = await client.call_tool("list_members", {})
            assert not res.is_error, res.content
            payload = _data(res.structured_content)
            # claude: host-excluded from task, ok in discussion
            # codex: frozen globally -> neither
            # grok: discussion-only -> discussion only
            # pi: wildcard (*) with only p1 frozen -> still available in both!
            # codebuddy: concurrency full -> neither
            # deepseek: uninstalled -> neither, reported in provider_errors
            assert payload["providers"] == {
                "task": ["pi"],
                "discussion": ["claude", "grok", "pi"],
            }
            assert payload["provider_errors"] == {"deepseek": "CLI is not installed"}
            assert "members" not in payload
            assert "accounts" not in payload
            assert "permissions" not in payload
            assert "provider_details" not in payload
            assert "seat" not in payload
            assert payload["host"] == "claude" and payload["host_source"] == "env"
            assert payload["orchestration"] == {"picker": "boss", "enabled": False}
            assert len(cast(list[str], payload["frozen"])) == 2
    finally:
        claim.release()


@pytest.mark.asyncio
async def test_overview_weighted_random_mixed_native_and_orchestration_task_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    _patch_installed(monkeypatch, {"claude", "codex", "grok"})

    _write_json(
        root / "members.json",
        {
            "version": 1,
            "clis": {
                "claude": {"models": {"c-fast": {"efforts": ["low"]}, "c-deep": {}}},
                "codex": {"models": {"x-1": {"efforts": ["high"]}}},
                "grok": {"models": {"g-1": {}}},
            },
            "modes": {
                "task": {
                    "codex": {"models": ["x-1"], "default": "x-1"},
                },
                "discussion": {
                    "claude": {"models": ["c-fast", "c-deep"], "default": "c-fast"},
                    "grok": {"models": ["g-1"], "default": "g-1"},
                },
            },
        },
    )
    _write_json(root / "orchestration.json", {"version": 1, "preset": "split"})
    _write_json(
        root / "seats.json",
        {
            "version": 1,
            "picker": "boss",
            "random_candidates": True,
            "enabled_roles": ["explorer", "worker"],
            "seats": [
                {
                    "id": "explorer-easy",
                    "kind": "explorer",
                    "role": "通用探索",
                    "description": "通用探索",
                    "access": "read",
                    "difficulty": "easy",
                    "provider": "claude",
                    "model": "c-fast",
                    "effort": "low",
                },
                {
                    "id": "explorer-medium",
                    "kind": "explorer",
                    "role": "通用探索",
                    "description": "通用探索",
                    "access": "read",
                    "difficulty": "medium",
                    "provider": "claude",
                    "model": "c-fast",
                    "weight": 2,
                    "fallbacks": [{"provider": "codex", "model": "x-1", "weight": 3}],
                },
                {
                    "id": "explorer-hard",
                    "kind": "explorer",
                    "role": "通用探索",
                    "description": "通用探索",
                    "access": "read",
                    "difficulty": "hard",
                    "provider": "claude",
                    "model": "c-fast",
                    "fallbacks": [{"provider": "claude", "model": "c-deep"}],
                },
                {
                    "id": "worker-hard",
                    "kind": "worker",
                    "role": "通用执行",
                    "description": "通用执行",
                    "access": "write",
                    "difficulty": "hard",
                    "provider": "codex",
                    "model": "x-1",
                    "fallbacks": [{"provider": "grok", "model": "g-1"}],
                },
                {
                    "id": "img-anime",
                    "kind": "image",
                    "role": "二次元生图",
                    "description": "插画风格",
                    "access": "write",
                    "provider": "codex",
                    "model": "x-1",
                    "fallbacks": [{"provider": "grok", "model": "g-1"}],
                },
            ],
        },
    )

    def _no_draw(_total: int) -> int:
        raise AssertionError("list_members must not perform random draws")

    monkeypatch.setattr(seat_fallbacks, "draw_below", _no_draw)

    async with Client(mcp_server.mcp) as client:
        res = await client.call_tool("list_members", {})
        assert not res.is_error, res.content
        payload = _data(res.structured_content)
        # Orchestration wipes internal modes["task"], yet task providers and seats stay intact.
        assert payload["providers"] == {
            "task": ["codex", "grok"],
            "discussion": ["claude", "grok"],
        }
        orch = _data(payload["orchestration"])
        assert orch["enabled"] is True and orch["selection"] == "weighted_random"
        exp = _data(orch["explorer"])
        # Single usable native seat keeps deterministic native handoff fields.
        assert exp["easy"] == {
            "candidates": 1,
            "usable": 1,
            "native": True,
            "provider": "claude",
            "model": "c-fast",
            "effort": "low",
        }
        # Mixed native + non-native weighted random pool does NOT claim native=True with one model.
        assert exp["medium"] == {
            "candidates": 2,
            "usable": 2,
            "native_candidates": 1,
        }
        # All-native 2-candidate weighted random pool marks native=True without picking a single model.
        assert exp["hard"] == {
            "candidates": 2,
            "usable": 2,
            "native": True,
            "native_candidates": 2,
        }
        # Multi-candidate non-native seat omits single-model fields and fallback_position under random.
        assert _data(orch["worker"])["hard"] == {"candidates": 2, "usable": 2}
        # Multi-candidate image seat stays ordered even when task seats use weighted_random.
        assert _data(orch["image_generation"])["img-anime"] == {
            "role": "二次元生图",
            "description": "插画风格",
            "candidates": 2,
            "usable": 2,
            "selection": "ordered",
        }

        # Task-only CLI (codex) models remain visible in list_members(provider="codex") without task default.
        codex_res = await client.call_tool("list_members", {"provider": "codex"})
        assert not codex_res.is_error, codex_res.content
        codex_payload = _data(codex_res.structured_content)
        assert codex_payload["available_modes"] == ["task"]
        assert codex_payload["members"] == [
            {"model": "x-1", "efforts": ["high"], "modes": ["task"]}
        ]


@pytest.mark.asyncio
async def test_seat_expansion_all_kinds_resets_determinism_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    _patch_installed(monkeypatch, {"claude", "codex", "grok"})

    _write_json(
        root / "accounts.json",
        {
            "version": 1,
            "accounts": [
                {
                    "id": "work",
                    "provider": "claude",
                    "label": "工作",
                    "dir": str(tmp_path / "secret-claude-work-dir"),
                    "managed": True,
                }
            ],
        },
    )
    _write_json(
        root / "members.json",
        {
            "version": 1,
            "clis": {
                "claude": {"models": {"c1": {"efforts": ["medium"]}}},
                "codex": {"models": {"x1": {"efforts": ["high"]}}},
                "grok": {"models": {"g1": {}}},
            },
            "modes": {},
        },
    )
    _write_json(root / "orchestration.json", {"version": 1, "preset": "split"})
    _write_json(
        root / "seats.json",
        {
            "version": 1,
            "picker": "boss",
            "random_candidates": True,
            "enabled_roles": ["explorer"],
            "seats": [
                {
                    "id": "explorer-medium",
                    "kind": "explorer",
                    "role": "通用探索",
                    "description": "通用探索",
                    "access": "read",
                    "difficulty": "medium",
                    "provider": "codex",
                    "model": "x1",
                    "effort": "high",
                    "weight": 4,
                    "fallbacks": [
                        {
                            "provider": "claude",
                            "account": "work",
                            "model": "c1",
                            "effort": "medium",
                            "weight": 2,
                        },
                        {"provider": "grok", "model": "g1", "weight": 1},
                    ],
                },
                {
                    "id": "spec-custom-1",
                    "kind": "custom",
                    "role": "调研",
                    "description": "深度调研",
                    "access": "read",
                    "difficulty": "hard",
                    "provider": "claude",
                    "model": "c1",
                },
                {
                    "id": "image-generator",
                    "kind": "image",
                    "role": "生图",
                    "description": "画图",
                    "access": "write",
                    "provider": "codex",
                    "model": "x1",
                    "fallbacks": [{"provider": "grok", "model": "g1"}],
                },
            ],
        },
    )
    _write_json(
        root / "review-slots.json",
        {
            "version": 1,
            "local": {
                "review-main": {
                    "provider": "codex",
                    "model": "x1",
                    "fallbacks": [{"provider": "claude", "account": "work", "model": "c1"}],
                }
            },
        },
    )
    # Candidate 0 (codex/x1): quota snapshot with reset; Candidate 2 (grok/g1): auth (no reset).
    reset_ms = int((time.time() + 3600) * 1000)
    _write_json(
        root / "quota.json",
        {
            "version": 1,
            "accounts": [
                {
                    "provider": "codex",
                    "account": None,
                    "checked_at": int(time.time() * 1000),
                    "groups": [
                        {
                            "name": "primary",
                            "windows": [
                                {"minutes": 300, "used_percent": 100.0, "resets_at": reset_ms}
                            ],
                        }
                    ],
                }
            ],
        },
    )
    provider_health.record(root, "grok", "auth", "g1")

    def _no_draw(_total: int) -> int:
        raise AssertionError("list_members(seat=...) must not call draw_below")

    monkeypatch.setattr(seat_fallbacks, "draw_below", _no_draw)

    async with Client(mcp_server.mcp) as client:
        # 1. Weighted-random ordinary seat: deterministic, exact weights, resets_at only when real.
        first = _data(
            (await client.call_tool("list_members", {"seat": "explorer-medium"})).structured_content
        )
        second = _data(
            (await client.call_tool("list_members", {"seat": "explorer-medium"})).structured_content
        )
        assert first == second
        assert set(first) == {"seat"}
        seat = _data(first["seat"])
        assert seat["id"] == "explorer-medium" and seat["selection"] == "weighted_random"
        assert seat["usable"] == 1 and "fallback_position" not in seat
        c0, c1, c2 = cast(list[dict[str, Any]], seat["candidates"])
        assert c0["position"] == 0 and c0["weight"] == 4 and c0["available"] is False
        assert c0["blocked_by"] == "quota" and c0["resets_at"].endswith("Z")
        assert c1 == {
            "position": 1,
            "weight": 2,
            "provider": "claude",
            "model": "c1",
            "effort": "medium",
            "account": "work",
            "available": True,
        }
        assert c2["position"] == 2 and c2["weight"] == 1 and c2["available"] is False
        assert c2["blocked_by"] == "cooldown" and "resets_at" not in c2

        # 2. Custom seat ID with native handoff.
        custom = _data(
            _data(
                (
                    await client.call_tool("list_members", {"seat": "spec-custom-1"})
                ).structured_content
            )["seat"]
        )
        assert (
            custom["id"] == "spec-custom-1"
            and custom["role"] == "调研"
            and custom["description"] == "深度调研"
        )
        assert custom["candidates"][0]["native"] is True

        # 3. Image seat stays ordered without weights.
        img = _data(
            _data(
                (
                    await client.call_tool("list_members", {"seat": "image-generator"})
                ).structured_content
            )["seat"]
        )
        assert img["selection"] == "ordered" and img["available"] is False
        assert all("weight" not in item for item in img["candidates"])

        # 4. Inherited review slot stays ordered without weights and reports prefer_different_family.
        rev = _data(
            _data(
                (
                    await client.call_tool("list_members", {"seat": "review-quick"})
                ).structured_content
            )["seat"]
        )
        assert rev["id"] == "review-quick" and rev["inherited_from"] == "review-main"
        assert rev["selection"] == "ordered" and rev["prefer_different_family"] is True
        assert rev["fallback_position"] == 1
        assert all("weight" not in item for item in rev["candidates"])

        # 5. Unconfigured review slot returns structured unconfigured detail.
        _write_json(root / "review-slots.json", {"version": 1, "local": {}})
        unconf = _data(
            _data(
                (await client.call_tool("list_members", {"seat": "review-main"})).structured_content
            )["seat"]
        )
        assert unconf["configured"] is False and unconf["available"] is False
        assert unconf["candidates"] == []

        # 6. Error handling: mutual exclusion, unknown seat, legacy review alias, unknown arg.
        both = await client.call_tool(
            "list_members", {"seat": "explorer-medium", "provider": "claude"}
        )
        assert both.is_error and "not both" in str(both.content)
        unknown = await client.call_tool("list_members", {"seat": "does-not-exist"})
        assert unknown.is_error and "Unknown seat" in str(unknown.content)
        legacy = await client.call_tool("list_members", {"seat": "correctness-reviewer"})
        assert legacy.is_error and "review-main" in str(legacy.content)
        extra = await client.call_tool("list_members", {"bogus": "x"})
        assert extra.is_error


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["subagent", "skip"])
async def test_specialist_accounts_follow_host_policy_even_without_model_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    _patch_installed(monkeypatch, {"claude"})
    _write_json(
        root / "cli-defaults.json",
        {"clis": {"claude": {"models": [{"id": "sonnet", "label": "Sonnet"}]}}},
    )
    _write_json(root / "orchestration.json", {"version": 1, "host_cli": {"claude": policy}})
    async with Client(mcp_server.mcp) as client:

        async def claude() -> dict[str, Any]:
            result = await client.call_tool("list_members", {"provider": "all"})
            return _data(_data(result.structured_content)["providers"]["claude"])

        entry = await claude()
        assert "task" not in entry["available_modes"]
        if policy == "subagent":
            assert entry["specialist_accounts"] == {"sonnet": ["default"]}
        else:
            assert "specialist_accounts" not in entry
        _write_json(
            root / "accounts.json",
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "Work",
                        "dir": str(tmp_path / "work"),
                        "managed": True,
                    }
                ],
            },
        )
        entry = await claude()
        assert entry["specialist_accounts"]["sonnet"] == (
            ["default", "work"] if policy == "subagent" else ["work"]
        )
        provider_health.record(root, "claude", "quota", "sonnet")
        assert (await claude())["specialist_accounts"] == {"sonnet": ["work"]}


@pytest.mark.asyncio
async def test_provider_single_and_all_merged_without_sensitive_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    secret_dir = tmp_path / "SUPER_SECRET_ACCOUNT_PATH_999"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    _patch_installed(monkeypatch, {"claude", "codex"})

    _write_json(
        root / "accounts.json",
        {
            "version": 1,
            "accounts": [
                {
                    "id": "work",
                    "provider": "claude",
                    "label": "工作账号",
                    "dir": str(secret_dir),
                    "managed": True,
                }
            ],
        },
    )
    _write_json(root / "permissions.json", {"version": 1, "clis": {"claude": "auto"}})
    _write_json(
        root / "members.json",
        {
            "version": 1,
            "clis": {
                "claude": {"models": {"c1": {"efforts": ["low", "high"], "effort": "low"}}},
                "codex": {"models": {"x1": {"efforts": ["high"]}}},
            },
            "modes": {
                "task": {"claude": {"models": ["c1"], "default": "c1"}, "codex": {"models": []}},
                "discussion": {
                    "claude": {"models": [], "default": "c1"},
                    "codex": {"models": ["x1"], "default": "x1"},
                },
            },
        },
    )
    provider_health.record(root, "codex", "quota", "x1")

    async with Client(mcp_server.mcp) as client:
        single = _data(
            (await client.call_tool("list_members", {"provider": "claude"})).structured_content
        )
        assert single["permission"] == "auto"
        assert single["available_modes"] == ["task", "discussion"]
        assert single["provider_details"]["any_model"] == ["discussion"]
        assert single["accounts"] == [
            {"id": "work", "label": "工作账号", "modes": ["task", "discussion"]}
        ]
        assert "host" not in single and "bots" not in single and "orchestration" not in single
        assert all("provider" not in row for row in single["members"])

        all_res = _data(
            (await client.call_tool("list_members", {"provider": "all"})).structured_content
        )
        raw = json.dumps(all_res, ensure_ascii=False)
        assert "SUPER_SECRET_ACCOUNT_PATH_999" not in raw
        assert set(all_res) == {"configured", "restricted", "providers"}
        providers_map = _data(all_res["providers"])
        assert set(providers_map) == set(get_args(ProviderName.__value__))
        assert providers_map["claude"]["permission"] == "auto"
        assert providers_map["claude"]["specialist_accounts"]["c1"] == ["default", "work"]
        assert providers_map["claude"]["accounts"] == [
            {"id": "work", "label": "工作账号", "modes": ["task", "discussion"]}
        ]
        assert providers_map["codex"]["any_model"] == ["task"]
        assert any("quota" in note for note in providers_map["codex"]["cooldowns"])
        assert providers_map["grok"]["installed"] is False
        assert "models" not in providers_map["grok"]
        assert "accounts" not in providers_map["grok"]
        assert "permission" not in providers_map["pi"]


@pytest.mark.asyncio
async def test_real_mcp_stdio_all_four_queries_and_schema(tmp_path: Path) -> None:
    root = tmp_path / "data"
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    home.mkdir()
    bin_dir.mkdir()
    write_fake_cli(bin_dir, "codex", "import sys; sys.exit(0)\n")
    write_fake_cli(bin_dir, "claude", "import sys; sys.exit(0)\n")

    _write_json(
        root / "accounts.json",
        {
            "version": 1,
            "accounts": [
                {
                    "id": "work",
                    "provider": "claude",
                    "label": "Work",
                    "dir": str(tmp_path / "private-claude-dir"),
                    "managed": True,
                }
            ],
        },
    )
    _write_json(
        root / "members.json",
        {
            "version": 1,
            "clis": {
                "claude": {"models": {"c1": {"efforts": ["low", "high"], "effort": "low"}}},
                "codex": {"models": {"x1": {"efforts": ["high"], "effort": "high"}}},
            },
            "modes": {
                "task": {"codex": {"models": ["x1"], "default": "x1"}},
                "discussion": {
                    "claude": {"models": [], "default": "c1"},
                    "codex": {"models": ["x1"], "default": "x1"},
                },
            },
        },
    )
    _write_json(root / "orchestration.json", {"version": 1, "preset": "split"})
    _write_json(
        root / "seats.json",
        {
            "version": 1,
            "picker": "boss",
            "random_candidates": True,
            "enabled_roles": ["explorer"],
            "seats": [
                {
                    "id": "explorer-medium",
                    "kind": "explorer",
                    "role": "通用探索",
                    "description": "通用探索",
                    "access": "read",
                    "difficulty": "medium",
                    "provider": "codex",
                    "model": "x1",
                    "effort": "high",
                    "weight": 3,
                    "fallbacks": [
                        {"provider": "claude", "account": "work", "model": "c1", "weight": 1}
                    ],
                }
            ],
        },
    )
    _write_json(
        root / "review-slots.json",
        {"version": 1, "local": {"review-main": {"provider": "codex", "model": "x1"}}},
    )

    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "HOME": str(home),
        "USERPROFILE": str(home),
        "AGENTNAVE_DATA_DIR": str(root),
        "AGENTNAVE_HOST": "claude",
        "AGENTNAVE_EXCLUDED_PROVIDERS": "claude",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "agentnave.mcp_server"],
        env=env,
        cwd=tmp_path,
    )
    async with Client(params) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert "list_members" in tools
        schema = tools["list_members"].input_schema
        assert schema.get("additionalProperties") is False
        assert "anyOf" not in schema["properties"]["provider"]
        assert "all" in schema["properties"]["provider"]["enum"]
        assert "minLength" not in schema["properties"]["seat"]

        def _parse(res: Any) -> dict[str, Any]:
            assert not res.is_error, res.content
            assert len(res.content) == 1 and isinstance(res.content[0], TextContent)
            parsed = json.loads(res.content[0].text)
            assert parsed == res.structured_content
            return cast(dict[str, Any], parsed)

        # 1. Default overview over real STDIO
        overview = _parse(await client.call_tool("list_members", {}))
        assert overview["providers"] == {
            "task": ["claude", "codex"],
            "discussion": ["claude", "codex"],
        }
        assert (
            "accounts" not in overview
            and "permissions" not in overview
            and "members" not in overview
        )
        assert overview["orchestration"]["selection"] == "weighted_random"
        assert overview["orchestration"]["explorer"]["medium"] == {"candidates": 2, "usable": 2}
        assert overview["review"]["review-main"] == {"candidates": 1, "usable": 1}

        # 2. Seat expansion over real STDIO
        seat_res = _parse(await client.call_tool("list_members", {"seat": "explorer-medium"}))
        assert set(seat_res) == {"seat"}
        assert [c["weight"] for c in seat_res["seat"]["candidates"]] == [3, 1]

        # 3. Single provider over real STDIO
        claude_res = _parse(await client.call_tool("list_members", {"provider": "claude"}))
        assert claude_res["provider_details"]["provider"] == "claude"
        assert claude_res["provider_details"]["any_model"] is True
        assert claude_res["accounts"] == [
            {"id": "work", "label": "Work", "modes": ["task", "discussion"]}
        ]
        assert "private-claude-dir" not in json.dumps(claude_res)

        # 4. All providers over real STDIO
        all_res = _parse(await client.call_tool("list_members", {"provider": "all"}))
        assert set(all_res["providers"]) == set(get_args(ProviderName.__value__))
        assert "private-claude-dir" not in json.dumps(all_res)

        # 5. Error paths over real STDIO
        assert (
            await client.call_tool(
                "list_members", {"provider": "claude", "seat": "explorer-medium"}
            )
        ).is_error
        assert (await client.call_tool("list_members", {"unknown_param": "x"})).is_error


@pytest.mark.asyncio
async def test_auto_seat_dispatch_does_not_call_mcp_list_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fake_cli import CLAUDE_OVER_PRINT

    root = tmp_path / "data"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_cli(bin_dir, "claude", CLAUDE_OVER_PRINT)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"codex"}))

    _write_json(
        root / "members.json",
        {"version": 1, "clis": {"claude": {"models": {"c1": {}}}}, "modes": {}},
    )
    _write_json(root / "orchestration.json", {"version": 1, "preset": "split"})
    _write_json(
        root / "seats.json",
        {
            "version": 1,
            "picker": "decision",
            "enabled_roles": ["explorer"],
            "seats": [
                {
                    "id": "explorer-easy",
                    "kind": "explorer",
                    "role": "通用探索",
                    "description": "通用探索",
                    "access": "read",
                    "difficulty": "easy",
                    "provider": "claude",
                    "model": "c1",
                }
            ],
        },
    )
    _write_json(root / "decision-keys.json", {"version": 1, "keys": {"gemini": "test-key"}})

    async def _forbid_mcp_list_members(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("seat='auto' must not call MCP list_members")

    monkeypatch.setattr(mcp_history, "list_members", _forbid_mcp_list_members)
    async with Client(mcp_server.mcp) as client:
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {"role": "check", "prompt": "inspect code", "seat": "auto", "access": "read"}
                ],
                "cwd": str(tmp_path),
            },
        )
        assert not started.is_error, started.content
        payload = _data(started.structured_content)
        assert _data(payload["recommendation"])["seat"] == "explorer-easy"
        await client.call_tool("wait", {"ids": [payload["invocation_id"]]})


@pytest.mark.asyncio
async def test_unrestricted_modes_and_wildcard_account_mode_differences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", frozenset({"claude"}))
    _patch_installed(monkeypatch, {"claude", "codex", "grok"})

    async with Client(mcp_server.mcp) as client:
        # 1. Missing members.json (configured=False): overview & provider agree on installed CLIs.
        missing = _data((await client.call_tool("list_members", {})).structured_content)
        assert missing["configured"] is False
        assert missing["providers"] == {
            "task": ["codex", "grok"],
            "discussion": ["claude", "codex", "grok"],
        }
        codex_missing = _data(
            (await client.call_tool("list_members", {"provider": "codex"})).structured_content
        )
        assert codex_missing["available_modes"] == ["task", "discussion"]

        # 2. Empty clis/modes and empty CLI models ({}): unrestricted modes remain available.
        unrestricted_docs: tuple[dict[str, object], ...] = (
            {"version": 1, "clis": {}, "modes": {}},
            {"version": 1, "clis": {"codex": {"models": {}}}, "modes": {}},
        )
        for doc in unrestricted_docs:
            _write_json(root / "members.json", doc)
            overview = _data((await client.call_tool("list_members", {})).structured_content)
            assert overview["providers"] == {
                "task": ["codex", "grok"],
                "discussion": ["claude", "codex", "grok"],
            }
            codex_p = _data(
                (await client.call_tool("list_members", {"provider": "codex"})).structured_content
            )
            assert codex_p["available_modes"] == ["task", "discussion"]

        # 3. Only task restricted -> discussion remains unrestricted for all installed CLIs.
        _write_json(
            root / "members.json",
            {
                "version": 1,
                "clis": {"grok": {"models": {"g1": {}}}},
                "modes": {"task": {"grok": {"models": ["g1"]}}},
            },
        )
        partial = _data((await client.call_tool("list_members", {})).structured_content)
        assert partial["providers"] == {
            "task": ["grok"],
            "discussion": ["grok", "claude", "codex"],
        }
        codex_disc = _data(
            (await client.call_tool("list_members", {"provider": "codex"})).structured_content
        )
        assert codex_disc["available_modes"] == ["discussion"]

        # 4. Explicit allowed_models pool with only an errored model stays unavailable even when unrestricted.
        _write_json(
            root / "members.json",
            {
                "version": 1,
                "clis": {
                    "codex": {
                        "models": {"bad": {"options": {"unknown": True}}},
                        "allowed_models": ["bad"],
                    }
                },
                "modes": {},
            },
        )
        pooled = _data((await client.call_tool("list_members", {})).structured_content)
        assert "codex" not in pooled["providers"]["task"]
        assert "codex" not in pooled["providers"]["discussion"]

        # 5. Host-excluded CLI with named account & wildcard (members=[]): account.modes clarifies work supports task.
        _write_json(
            root / "accounts.json",
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "Work",
                        "dir": str(tmp_path / "claude-work"),
                        "managed": True,
                    }
                ],
            },
        )
        _write_json(
            root / "members.json",
            {
                "version": 1,
                "clis": {"claude": {"models": {}}},
                "modes": {
                    "task": {"claude": {"models": []}},
                    "discussion": {"claude": {"models": []}},
                },
            },
        )
        wildcard_claude = _data(
            (await client.call_tool("list_members", {"provider": "claude"})).structured_content
        )
        assert wildcard_claude["provider_details"]["permitted"] is False
        assert wildcard_claude["provider_details"]["any_model"] is True
        assert wildcard_claude["available_modes"] == ["task", "discussion"]
        assert wildcard_claude["members"] == []
        assert wildcard_claude["accounts"] == [
            {"id": "work", "label": "Work", "modes": ["task", "discussion"]}
        ]


@pytest.mark.asyncio
async def test_orchestration_enabled_task_availability_matches_apply_task_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.task_start import apply_task_defaults

    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    host = Host("claude", "env")
    excluded = frozenset({"claude"})
    monkeypatch.setattr(mcp_runtime, "HOST", host)
    monkeypatch.setattr(mcp_runtime, "EXCLUDED_PROVIDERS", excluded)
    _patch_installed(monkeypatch, {"claude", "codex", "grok"})
    _write_json(root / "orchestration.json", {"version": 1, "preset": "split"})
    _write_json(root / "seats.json", {"version": 1, "picker": "boss", "enabled_roles": []})

    cases: tuple[tuple[dict[str, object], list[str], list[str], list[str]], ...] = (
        # (members.json, expected task providers, expected discussion providers, expected codex available_modes)
        (
            {"version": 1, "clis": {}, "modes": {}},
            ["codex", "grok"],
            ["claude", "codex", "grok"],
            ["task", "discussion"],
        ),
        (
            {"version": 1, "clis": {"grok": {"models": {"g1": {}}}}, "modes": {}},
            ["grok", "codex"],
            ["grok", "claude", "codex"],
            ["task", "discussion"],
        ),
        (
            {
                "version": 1,
                "clis": {"grok": {"models": {"g1": {}}}},
                "modes": {"discussion": {"grok": {"models": ["g1"]}}},
            },
            ["grok", "codex"],
            ["grok"],
            ["task"],
        ),
        # Inherited discussion model pool with only an errored model must NOT be bypassed.
        (
            {
                "version": 1,
                "clis": {"grok": {"models": {"bad": {"options": {"unknown": True}}}}},
                "modes": {"discussion": {"grok": {"models": ["bad"]}}},
            },
            ["codex"],
            [],
            ["task"],
        ),
        # Both task and discussion present with empty objects -> cli_confirmed is False for all.
        (
            {"version": 1, "clis": {}, "modes": {"task": {}, "discussion": {}}},
            [],
            [],
            [],
        ),
    )

    async with Client(mcp_server.mcp) as client:
        for doc, exp_task, exp_disc, exp_codex in cases:
            _write_json(root / "members.json", doc)
            overview = _data((await client.call_tool("list_members", {})).structured_content)
            assert overview["providers"] == {"task": exp_task, "discussion": exp_disc}
            codex_p = _data(
                (await client.call_tool("list_members", {"provider": "codex"})).structured_content
            )
            assert codex_p["available_modes"] == exp_codex
            # Cross-check against real apply_task_defaults for codex.
            if "task" in exp_codex:
                apply_task_defaults("codex", None, {}, [], excluded, host)
            else:
                with pytest.raises(ValueError, match="disabled in the App"):
                    apply_task_defaults("codex", None, {}, [], excluded, host)
