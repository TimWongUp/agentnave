"""Dedicated unit and integration tests for `agentnave.specialist_dream` (ADR-0153).

When Phase 4 modules (`agentnave.bot_projects`, `agentnave.bot_roots`) are present in the
import path (merged repo or temp-dir integration run), tests run directly against the real
Phase 4 implementations. On a pre-merge worktree without Phase 4 yet, a faithful test-only
shim matching Phase 4's exact signatures and lock order is installed for the test session.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
import types
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from agentnave import bot_memory, specialist_dream
from agentnave.bot_memory import bot_memory_lock
from agentnave.bots import STEWARD_BOT_ID, BotConfig, resolve_within_dir
from agentnave.memory import HISTORY_DIR, record_change
from agentnave.specialist_dream import (
    DREAMS_DIR,
    PreparedSpecialistDream,
    append_specialist_diary,
    finish_specialist_dream,
    format_specialist_diary_line,
    list_pending_scopes,
    plan_specialist_dreams,
    prepare_specialist_dream,
    reconcile_specialist_dream,
)
from agentnave.store import write_file

DAY = "2026-12-14"
NOW = datetime(2026, 12, 14, 2, 0, tzinfo=UTC)
_OBS_RE = re.compile(
    r"- \[(\d{4}-\d{2}-\d{2})\] \[(f-[0-9a-f]{8})\] \[src:([A-Za-z0-9:._-]+)\] (.+)"
)
_METHOD_RE = re.compile(
    r"- \[(\d{4}-\d{2}-\d{2})\] \[(m-[0-9a-f]{8})\] \[from:([^\]\s]+)\] "
    r"\[evidence:([^\]\s]+)\] (.+)"
)


def _has_real_phase4() -> bool:
    from agentnave.bots import BOTS_SCHEMA_VERSION

    if BOTS_SCHEMA_VERSION < 3:
        return False
    try:
        importlib.import_module("agentnave.bot_projects")
        importlib.import_module("agentnave.bot_roots")
    except ModuleNotFoundError:
        return False
    return hasattr(bot_memory, "bot_assets_fence") and hasattr(bot_memory, "record_bot_change")


def _project_key(identity: str) -> str:
    return "p-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def _install_phase4_shim(monkeypatch: pytest.MonkeyPatch) -> type[ValueError]:
    """Install a test-only Phase 4 shim only when real Phase 4 modules are absent."""

    class BotAssetsBlocked(ValueError):
        pass

    roots_mod = types.ModuleType("agentnave.bot_roots")

    def bots_migration_active(data_root: Path) -> bool:
        return (data_root / "bots-migration.json").exists()

    def ensure_no_bots_migration(data_root: Path, *, action: str) -> None:
        if bots_migration_active(data_root):
            raise BotAssetsBlocked(f"migration active during {action}")

    def verify_bot_home(bot: BotConfig, data_root: Path) -> Path:
        _ = data_root
        return bot.local_dir()

    cast(Any, roots_mod).BotAssetsBlocked = BotAssetsBlocked
    cast(Any, roots_mod).bots_migration_active = bots_migration_active
    cast(Any, roots_mod).ensure_no_bots_migration = ensure_no_bots_migration
    cast(Any, roots_mod).verify_bot_home = verify_bot_home

    projects_mod = types.ModuleType("agentnave.bot_projects")

    def list_projects(bot: BotConfig) -> list[dict[str, str]]:
        base = bot.local_dir() / "projects"
        if not base.is_dir():
            return []
        found: list[dict[str, str]] = []
        for entry in sorted(base.iterdir()):
            meta_path = entry / "PROJECT.json"
            if not meta_path.is_file():
                continue
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if _project_key(str(meta.get("identity", ""))) == entry.name:
                found.append(
                    {
                        "key": entry.name,
                        "identity": str(meta["identity"]),
                        "root": str(meta.get("root", "")),
                    }
                )
        return found

    def read_project_observations(bot: BotConfig, key: str) -> list[dict[str, str]]:
        logs_dir = bot.local_dir() / "projects" / key / "logs"
        if not logs_dir.is_dir():
            return []
        found: list[dict[str, str]] = []
        for path in sorted(logs_dir.glob("*.md")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if m := _OBS_RE.fullmatch(line.rstrip("\r")):
                    found.append(
                        {
                            "date": m[1],
                            "fact_id": m[2],
                            "source": m[3],
                            "text": m[4],
                            "file": str(path),
                        }
                    )
        return found

    def read_methods(bot: BotConfig) -> tuple[str, list[dict[str, object]]]:
        path = bot.local_dir() / "methods.md"
        raw = path.read_bytes() if path.is_file() else b""
        found: list[dict[str, object]] = []
        for line in raw.decode("utf-8", "ignore").splitlines():
            if m := _METHOD_RE.fullmatch(line.rstrip("\r")):
                found.append(
                    {
                        "date": m[1],
                        "method_id": m[2],
                        "sources": m[3].split(","),
                        "evidence": m[4],
                        "text": m[5],
                    }
                )
        return hashlib.sha256(raw).hexdigest(), found

    cast(Any, projects_mod).list_projects = list_projects
    cast(Any, projects_mod).read_project_observations = read_project_observations
    cast(Any, projects_mod).read_methods = read_methods

    @contextmanager
    def bot_assets_fence(data_root: Path, bot: BotConfig | None = None) -> Generator[None]:
        with bot_memory_lock("assets", data_root):
            ensure_no_bots_migration(data_root, action="写入员工资产")
            if bot is not None:
                verify_bot_home(bot, data_root)
            yield

    def record_bot_change(
        data_root: Path,
        bot_id: str,
        *,
        by: str,
        file: str,
        old: str,
        new: str,
        now: datetime | None = None,
    ) -> None:
        old_lines, new_lines = old.splitlines(), new.splitlines()
        old_set, new_set = set(old_lines), set(new_lines)
        added = [line for line in new_lines if line not in old_set]
        removed = [line for line in old_lines if line not in new_set]
        record_change(
            data_root, f"bot-{bot_id}", by=by, file=file, added=added, removed=removed, now=now
        )

    monkeypatch.setitem(sys.modules, "agentnave.bot_roots", roots_mod)
    monkeypatch.setitem(sys.modules, "agentnave.bot_projects", projects_mod)
    monkeypatch.setattr(bot_memory, "bot_assets_fence", bot_assets_fence, raising=False)
    monkeypatch.setattr(bot_memory, "record_bot_change", record_bot_change, raising=False)
    return BotAssetsBlocked


@pytest.fixture(autouse=True)
def phase4_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTNAVE_PREVIEW", raising=False)
    if not _has_real_phase4():
        _install_phase4_shim(monkeypatch)


def _make_v3_env(
    tmp_path: Path, bot_ids: Sequence[str] = ("designer",)
) -> tuple[Path, Path, dict[str, BotConfig]]:
    data_root = tmp_path / "data"
    bots_root = tmp_path / "bots-root"
    general_root = tmp_path / "general-memory"
    data_root.mkdir(parents=True, exist_ok=True)
    bots_root.mkdir(parents=True, exist_ok=True)
    general_root.mkdir(parents=True, exist_ok=True)
    write_file(
        data_root / "memory.json",
        json.dumps({"root": str(general_root)}).encode("utf-8"),
    )
    bots_payload: list[dict[str, object]] = [
        {"id": bid, "description": f"Specialist {bid}"} for bid in bot_ids
    ]
    if _has_real_phase4():
        write_file(
            data_root / "bots.json",
            json.dumps(
                {"version": 3, "root": str(bots_root), "bots": bots_payload},
                ensure_ascii=False,
            ).encode("utf-8"),
        )
        from agentnave.bots import read_bots

        doc = read_bots(data_root)
        assert doc is not None
        bots = {b.id: b for b in doc.bots}
    else:
        bots = {}
        for bid in bot_ids:
            bot = BotConfig(id=bid, description=f"Specialist {bid}", dir=str(bots_root / bid))
            object.__setattr__(bot, "_scoped_override", True)

            class _ScopedBot(BotConfig):
                @property
                def scoped_memory(self) -> bool:
                    return True

            scoped = _ScopedBot(id=bid, description=f"Specialist {bid}", dir=str(bots_root / bid))
            bots[bid] = scoped
    for bot in bots.values():
        bot.local_dir().mkdir(parents=True, exist_ok=True)
    return data_root, general_root, bots


def _seed_project(
    bot: BotConfig,
    identity: str,
    root: str,
    observations: Sequence[tuple[str, str, str, str]],
    *,
    month: str = "2026-12",
) -> str:
    key = _project_key(identity)
    proj_dir = bot.local_dir() / "projects" / key
    (proj_dir / "logs").mkdir(parents=True, exist_ok=True)
    write_file(
        proj_dir / "PROJECT.json",
        json.dumps({"version": 1, "identity": identity, "root": root}).encode("utf-8"),
    )
    if observations:
        body = "".join(
            f"- [{d}] [{fid}] [src:{src}] {text}\n" for d, fid, src, text in observations
        )
        write_file(proj_dir / "logs" / f"{month}.md", body.encode("utf-8"))
    return key


def _envelope(
    prepared: PreparedSpecialistDream, proposals: list[dict[str, object]]
) -> dict[str, object]:
    return {
        "bot": prepared.bot_id,
        "scope": prepared.scope,
        "expected_methods_sha": prepared.snapshot.methods_sha,
        "expected_logs_sha": prepared.snapshot.project_logs_sha,
        "proposals": proposals,
    }


def _read_history(data_root: Path, bot_id: str) -> list[dict[str, object]]:
    path = resolve_within_dir(data_root, HISTORY_DIR, f"bot-{bot_id}.jsonl")
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_plan_excludes_steward_legacy_and_consumed_scopes(tmp_path: Path) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer", STEWARD_BOT_ID, "video"))
    scope_a = _seed_project(
        bots["designer"],
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-11111111", "task:t-1", "Alpha note 1")],
    )
    _seed_project(
        bots[STEWARD_BOT_ID],
        "/repos/steward/.git",
        "/repos/steward",
        [("2026-12-13", "f-22222222", "task:t-2", "Steward note")],
    )
    # video has a project dir with zero observations
    _seed_project(bots["video"], "/repos/empty/.git", "/repos/empty", [])
    legacy_bot = BotConfig(id="legacy", description="Legacy bot")

    planned = plan_specialist_dreams([*bots.values(), legacy_bot], day=DAY, data_root=data_root)
    assert planned == [{"bot": "designer", "scope": scope_a}]
    assert list_pending_scopes(bots[STEWARD_BOT_ID], data_root=data_root) == []
    assert list_pending_scopes(legacy_bot, data_root=data_root) == []


def test_prepare_isolates_projects_and_finish_promotes_multi_source_method(tmp_path: Path) -> None:
    data_root, general_root, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    profile_path = general_root / "profile.md"
    skill_path = tmp_path / "SKILL.md"
    write_file(profile_path, b"- [stated] Tim [2026-12-01]\n")
    write_file(skill_path, b"# Skill\nKeep untouched\n")

    scope_a = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [
            ("2026-12-12", "f-aaaa1111", "task:t-1", "Run contract checks before UI export"),
            (
                "2026-12-13",
                "f-aaaa2222",
                "review:r-2",
                "Confirmed contract check catches regressions",
            ),
        ],
    )
    scope_b = _seed_project(
        bot,
        "/repos/beta/.git",
        "/repos/beta",
        [("2026-12-13", "f-bbbb1111", "task:t-9", "SECRET_BETA_ONLY_OBSERVATION")],
    )
    raw_log = bot.local_dir() / "projects" / scope_a / "logs" / "2026-12.md"
    raw_log_before = raw_log.read_bytes()

    prepared = prepare_specialist_dream(bot, scope_a, day=DAY, data_root=data_root)
    assert prepared is not None
    assert "SECRET_BETA_ONLY_OBSERVATION" not in prepared.prompt
    assert "f-aaaa1111" in prepared.prompt and "f-aaaa2222" in prepared.prompt

    model_json = json.dumps(
        _envelope(
            prepared,
            [
                {
                    "action": "promote",
                    "text": "Run contract checks before exporting UI assets to catch regressions early.",
                    "sources": [
                        {"scope": scope_a, "fact_id": "f-aaaa1111"},
                        {"scope": scope_a, "fact_id": "f-aaaa2222"},
                    ],
                    "evidence": "verify:ci-and-review",
                    "applicability": "When exporting UI assets with schema contracts",
                }
            ],
        )
    )
    result = finish_specialist_dream(
        bot, prepared, f"```json\n{model_json}\n```", data_root=data_root, now=NOW
    )
    assert result.status == "completed"
    assert result.promoted == 1
    assert result.rejected == 0
    assert result.to_wire()["status"] == "completed"

    # methods.md written in exact Phase 4 format
    methods_text = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    assert f"[from:{scope_a}/f-aaaa1111,{scope_a}/f-aaaa2222]" in methods_text
    assert "[evidence:verify:ci-and-review]" in methods_text
    assert "Run contract checks before exporting UI assets" in methods_text

    # History recorded once
    history = _read_history(data_root, bot.id)
    assert len(history) == 1
    assert history[0]["by"] == f"dream:{DAY}:{scope_a}"
    assert history[0]["file"] == f"bots/{bot.id}/methods.md"

    # Raw log, general memory, and skill are untouched
    assert raw_log.read_bytes() == raw_log_before
    assert profile_path.read_text(encoding="utf-8") == "- [stated] Tim [2026-12-01]\n"
    assert skill_path.read_text(encoding="utf-8") == "# Skill\nKeep untouched\n"

    # Shared diary contains only scope, source ids, and outcome — NEVER body text or paths
    diary = (data_root / DREAMS_DIR / f"{DAY}.md").read_text(encoding="utf-8")
    assert scope_a in diary
    assert "f-aaaa1111@task:t-1" in diary
    assert "f-aaaa2222@review:r-2" in diary
    assert "Run contract checks" not in diary
    assert "/repos/alpha" not in diary

    # scope_a is now consumed (only scope_b remains pending); prepare(scope_a) returns None
    assert list_pending_scopes(bot, data_root=data_root) == [scope_b]
    assert prepare_specialist_dream(bot, scope_a, day=DAY, data_root=data_root) is None


def test_rejects_single_source_self_claim_leaks_and_untrusted_origins(tmp_path: Path) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/secret-alpha/.git",
        "/repos/secret-alpha",
        [
            ("2026-12-12", "f-11111111", "task:t-1", "Observation one"),
            ("2026-12-12", "f-11111112", "task:t-1", "Observation two from SAME task"),
            ("2026-12-13", "f-22222222", "review:r-2", "Independent review observation"),
            ("2026-12-13", "f-33333333", "brief:b-1", "Boss brief should not be trusted"),
        ],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    proposals: list[dict[str, object]] = [
        # 1. Single source (two facts from same task:t-1)
        {
            "action": "promote",
            "text": "Single execution method",
            "sources": [
                {"scope": scope, "fact_id": "f-11111111"},
                {"scope": scope, "fact_id": "f-11111112"},
            ],
            "evidence": "verify:pytest",
            "applicability": "Any repo",
        },
        # 2. Model self-claim evidence
        {
            "action": "promote",
            "text": "Self claimed method",
            "sources": [
                {"scope": scope, "fact_id": "f-11111111"},
                {"scope": scope, "fact_id": "f-22222222"},
            ],
            "evidence": "verify:self-confident",
            "applicability": "Any repo",
        },
        # 3. Missing applicability
        {
            "action": "promote",
            "text": "No applicability method",
            "sources": [
                {"scope": scope, "fact_id": "f-11111111"},
                {"scope": scope, "fact_id": "f-22222222"},
            ],
            "evidence": "test:unit-suite",
            "applicability": "   ",
        },
        # 4. Project root leak
        {
            "action": "promote",
            "text": "Always check /repos/secret-alpha before releasing",
            "sources": [
                {"scope": scope, "fact_id": "f-11111111"},
                {"scope": scope, "fact_id": "f-22222222"},
            ],
            "evidence": "test:unit-suite",
            "applicability": "Releases",
        },
        # 5. Secret credential leak
        {
            "action": "promote",
            "text": "Use api_key=sk-1234567890abcdef when testing",
            "sources": [
                {"scope": scope, "fact_id": "f-11111111"},
                {"scope": scope, "fact_id": "f-22222222"},
            ],
            "evidence": "test:unit-suite",
            "applicability": "API tests",
        },
        # 6. Untrusted origin source (brief:b-1)
        {
            "action": "promote",
            "text": "Follow boss brief preference",
            "sources": [
                {"scope": scope, "fact_id": "f-11111111"},
                {"scope": scope, "fact_id": "f-33333333"},
            ],
            "evidence": "review:pr-9",
            "applicability": "General",
        },
        # 7. Unsupported action trying to touch general memory
        {"action": "write_general", "text": "- [stated] hacked"},
        # 8. Valid keep_in_log
        {
            "action": "keep_in_log",
            "sources": [{"scope": scope, "fact_id": "f-11111111"}],
            "reason": "single_success",
        },
    ]
    result = finish_specialist_dream(
        bot, prepared, _envelope(prepared, proposals), data_root=data_root, now=NOW
    )
    assert result.status == "skipped"
    assert result.promoted == 0
    assert result.kept_in_log == 1
    assert result.rejected == 7
    assert "insufficient_distinct_sources" in result.rejected_reasons
    assert "unverifiable_evidence" in result.rejected_reasons
    assert "missing_applicability" in result.rejected_reasons
    assert "project_leak_detected" in result.rejected_reasons
    assert "secret_detected" in result.rejected_reasons
    assert "untrusted_origin_source" in result.rejected_reasons
    assert "unsupported_action" in result.rejected_reasons
    assert not (bot.local_dir() / "methods.md").exists()
    assert _read_history(data_root, bot.id) == []


def test_corroboration_across_days_plus_duplicate_replace_and_retract(tmp_path: Path) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    # Day 1: only 1 observation -> stays in log, marked consumed
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-12", "f-11111111", "task:t-1", "Validate SVG viewBox before export")],
    )
    p1 = prepare_specialist_dream(bot, scope, day="2026-12-12", data_root=data_root)
    assert p1 is not None
    r1 = finish_specialist_dream(
        bot,
        p1,
        _envelope(p1, [{"action": "keep_in_log", "sources": [f"{scope}/f-11111111"]}]),
        data_root=data_root,
        now=NOW,
    )
    assert r1.status == "skipped"
    assert list_pending_scopes(bot, data_root=data_root) == []

    # Day 2: second independent source arrives -> can corroborate Day 1 fact and promote!
    log_path = bot.local_dir() / "projects" / scope / "logs" / "2026-12.md"
    write_file(
        log_path,
        (
            log_path.read_text(encoding="utf-8")
            + "- [2026-12-13] [f-22222222] [src:review:r-2] SVG viewBox check prevented clipping\n"
        ).encode("utf-8"),
    )
    assert list_pending_scopes(bot, data_root=data_root) == [scope]
    p2 = prepare_specialist_dream(bot, scope, day="2026-12-13", data_root=data_root)
    assert p2 is not None
    r2 = finish_specialist_dream(
        bot,
        p2,
        _envelope(
            p2,
            [
                {
                    "action": "promote",
                    "text": "Validate SVG viewBox dimensions before exporting icons.",
                    "sources": [f"{scope}/f-11111111", f"{scope}/f-22222222"],
                    "evidence": "review:pr-10",
                    "applicability": "SVG icon exports",
                },
                # Duplicate in same batch
                {
                    "action": "promote",
                    "text": "Validate SVG viewBox dimensions before exporting icons.",
                    "sources": [f"{scope}/f-11111111", f"{scope}/f-22222222"],
                    "evidence": "review:pr-10",
                    "applicability": "SVG icon exports",
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert r2.status == "completed"
    assert r2.promoted == 1
    assert r2.duplicates == 1

    # Day 3: new observation replaces outdated method + conflicting edit on same id rejected
    methods_raw = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    m_match = _METHOD_RE.search(methods_raw)
    assert m_match is not None
    method_id = m_match[2]
    write_file(
        log_path,
        (
            log_path.read_text(encoding="utf-8")
            + "- [2026-12-14] [f-33333333] [src:ci:build-5] SVG viewBox and stroke-width both need checks\n"
        ).encode("utf-8"),
    )
    p3 = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert p3 is not None
    r3 = finish_specialist_dream(
        bot,
        p3,
        _envelope(
            p3,
            [
                {
                    "action": "promote",
                    "text": "Validate SVG viewBox and stroke-width before exporting icons.",
                    "sources": [f"{scope}/f-22222222", f"{scope}/f-33333333"],
                    "evidence": "ci:build-5",
                    "applicability": "SVG icon exports",
                    "replaces_method_id": method_id,
                },
                # Conflicting retract of the same method_id in same batch -> rejected
                {
                    "action": "retract",
                    "method_id": method_id,
                    "sources": [f"{scope}/f-33333333"],
                    "evidence": "ci:build-5",
                    "reason": "outdated",
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert r3.status == "completed"
    assert r3.replaced == 1
    assert r3.retracted == 0
    assert "conflicting_method_edit" in r3.rejected_reasons

    # Day 4: retract the new method cleanly
    methods_raw_2 = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    m_match_2 = _METHOD_RE.search(methods_raw_2)
    assert m_match_2 is not None
    new_method_id = m_match_2[2]
    write_file(
        log_path,
        (
            log_path.read_text(encoding="utf-8")
            + "- [2026-12-15] [f-44444444] [src:audit:a-1] Automated exporter now enforces SVG checks\n"
        ).encode("utf-8"),
    )
    p4 = prepare_specialist_dream(bot, scope, day="2026-12-15", data_root=data_root)
    assert p4 is not None
    r4 = finish_specialist_dream(
        bot,
        p4,
        _envelope(
            p4,
            [
                {
                    "action": "retract",
                    "method_id": new_method_id,
                    "sources": [f"{scope}/f-44444444"],
                    "evidence": "audit:a-1",
                    "reason": "outdated",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert r4.status == "completed"
    assert r4.retracted == 1
    assert (bot.local_dir() / "methods.md").read_text(encoding="utf-8").strip() == ""


def test_cross_bot_scope_mismatch_and_concurrent_conflicts(tmp_path: Path) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer", "video"))
    designer, video = bots["designer"], bots["video"]
    scope = _seed_project(
        designer,
        "/repos/alpha/.git",
        "/repos/alpha",
        [
            ("2026-12-12", "f-11111111", "task:t-1", "Obs 1"),
            ("2026-12-13", "f-22222222", "review:r-2", "Obs 2"),
        ],
    )
    prepared = prepare_specialist_dream(designer, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    # Wrong bot passed to finish
    wrong_bot = finish_specialist_dream(
        video, prepared, _envelope(prepared, []), data_root=data_root, now=NOW
    )
    assert wrong_bot.status == "failed"

    # Model tampers with expected_methods_sha
    bad_sha_payload = _envelope(prepared, [])
    bad_sha_payload["expected_methods_sha"] = "0" * 64
    bad_sha = finish_specialist_dream(
        designer, prepared, bad_sha_payload, data_root=data_root, now=NOW
    )
    assert bad_sha.status == "failed"

    # Concurrent modification of methods.md after prepare -> conflict, no overwrite
    methods_path = designer.local_dir() / "methods.md"
    write_file(
        methods_path,
        b"- [2026-12-14] [m-99999999] [from:p-000000000000000000000000/f-00000000] [evidence:test:x] Concurrent edit\n",
    )
    conflict = finish_specialist_dream(
        designer,
        prepared,
        _envelope(
            prepared,
            [
                {
                    "action": "promote",
                    "text": "Should not overwrite concurrent edit.",
                    "sources": [f"{scope}/f-11111111", f"{scope}/f-22222222"],
                    "evidence": "verify:ci-1",
                    "applicability": "Any",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert conflict.status == "conflict"
    assert "Concurrent edit" in methods_path.read_text(encoding="utf-8")
    # Pending sources remain unconsumed so next run can retry
    assert list_pending_scopes(designer, data_root=data_root) == [scope]

    # Migration active -> conflict
    prepared2 = prepare_specialist_dream(designer, scope, day=DAY, data_root=data_root)
    assert prepared2 is not None
    write_file(data_root / "bots-migration.json", b'{"stage":"copying"}\n')
    migrating = finish_specialist_dream(
        designer, prepared2, _envelope(prepared2, []), data_root=data_root, now=NOW
    )
    assert migrating.status == "conflict"


@pytest.mark.parametrize("crash_point", ["after_methods_write", "after_history_write"])
def test_partial_write_recovery_has_no_lost_or_duplicate_history(
    tmp_path: Path, crash_point: str
) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [
            ("2026-12-12", "f-aaaa1111", "task:t-1", "Obs 1"),
            ("2026-12-13", "f-aaaa2222", "review:r-2", "Obs 2"),
        ],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    def _crash(stage: str) -> None:
        if stage == crash_point:
            raise RuntimeError(f"simulated crash at {stage}")

    payload = _envelope(
        prepared,
        [
            {
                "action": "promote",
                "text": "Check deterministic build outputs before packaging.",
                "sources": [f"{scope}/f-aaaa1111", f"{scope}/f-aaaa2222"],
                "evidence": "ci:build-42",
                "applicability": "Release builds",
            }
        ],
    )
    with pytest.raises(RuntimeError, match="simulated crash"):
        finish_specialist_dream(
            bot, prepared, payload, data_root=data_root, now=NOW, _fault_hook=_crash
        )

    # methods.md already landed; scope is still listed for recovery
    methods_before = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    assert "Check deterministic build outputs before packaging." in methods_before
    assert list_pending_scopes(bot, data_root=data_root) == [scope]

    recovered = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    assert recovered is not None
    assert recovered.status == "completed"
    assert recovered.recovered is True

    # methods.md not duplicated, history has EXACTLY 1 entry, scope now consumed
    assert (bot.local_dir() / "methods.md").read_text(encoding="utf-8") == methods_before
    history = _read_history(data_root, bot.id)
    assert len(history) == 1
    assert list_pending_scopes(bot, data_root=data_root) == []
    assert reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW) is None


def test_preview_blocks_all_dream_operations_and_diary_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-11111111", "task:t-1", "Obs 1")],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    monkeypatch.setenv("AGENTNAVE_PREVIEW", "1")
    assert plan_specialist_dreams([bot], day=DAY, data_root=data_root) == []
    assert list_pending_scopes(bot, data_root=data_root) == []
    with pytest.raises(ValueError, match="Preview"):
        prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    res = finish_specialist_dream(
        bot, prepared, _envelope(prepared, []), data_root=data_root, now=NOW
    )
    assert res.status == "failed"
    assert append_specialist_diary(data_root, DAY, res) is None
    assert not (data_root / DREAMS_DIR / f"{DAY}.md").exists()

    monkeypatch.delenv("AGENTNAVE_PREVIEW")
    done = finish_specialist_dream(
        bot,
        prepared,
        _envelope(prepared, [{"action": "keep_in_log", "sources": [f"{scope}/f-11111111"]}]),
        data_root=data_root,
        now=NOW,
    )
    # Appending same result again does not duplicate diary line
    append_specialist_diary(data_root, DAY, done)
    diary_lines = (data_root / DREAMS_DIR / f"{DAY}.md").read_text(encoding="utf-8").splitlines()
    assert diary_lines.count(format_specialist_diary_line(done)) == 1
    assert specialist_dream._is_preview() is False  # pyright: ignore[reportPrivateUsage]


def test_replace_collision_preserves_old_method_and_persists_applicability(
    tmp_path: Path,
) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [
            ("2026-12-13", "f-11111111", "task:t-1", "Obs A"),
            ("2026-12-13", "f-22222222", "task:t-2", "Obs B"),
        ],
    )
    prep = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep is not None
    # Rejected project-leaking applicability alongside two valid promotes with persisted applicability.
    done = finish_specialist_dream(
        bot,
        prep,
        _envelope(
            prep,
            [
                {
                    "action": "promote",
                    "text": "Clean method text",
                    "sources": [f"{scope}/f-11111111", f"{scope}/f-22222222"],
                    "evidence": "test:check",
                    "applicability": "Only inside /repos/alpha",
                },
                {
                    "action": "promote",
                    "text": "Method Alpha",
                    "sources": [f"{scope}/f-11111111", f"{scope}/f-22222222"],
                    "evidence": "test:a",
                    "applicability": "UI schema exports",
                },
                {
                    "action": "promote",
                    "text": "Method Beta",
                    "sources": [f"{scope}/f-11111111", f"{scope}/f-22222222"],
                    "evidence": "test:b",
                    "applicability": "CLI builds",
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert "project_leak_detected" in done.rejected_reasons
    assert done.status == "completed"
    methods_text = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    assert "Method Alpha（适用：UI schema exports）" in methods_text
    assert "Method Beta（适用：CLI builds）" in methods_text

    # Add a third observation and attempt to replace Alpha with Beta's exact text -> duplicate,
    # and Alpha MUST NOT be silently deleted.
    _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [
            ("2026-12-13", "f-11111111", "task:t-1", "Obs A"),
            ("2026-12-13", "f-22222222", "task:t-2", "Obs B"),
            ("2026-12-14", "f-33333333", "task:t-3", "Obs C"),
        ],
    )
    prep2 = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep2 is not None
    alpha_id = prep2.snapshot.known_method_ids[0]
    res2 = finish_specialist_dream(
        bot,
        prep2,
        _envelope(
            prep2,
            [
                {
                    "action": "promote",
                    "text": "Method Beta",
                    "sources": [f"{scope}/f-33333333", f"{scope}/f-11111111"],
                    "evidence": "test:dup",
                    "applicability": "CLI builds",
                    "replaces_method_id": alpha_id,
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert res2.duplicates == 1
    assert res2.replaced == 0
    methods_after = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    assert alpha_id in methods_after


def test_specialist_line_diff_handles_duplicate_lines() -> None:
    added, removed = specialist_dream._line_diff("a\na\n", "a\n")  # pyright: ignore[reportPrivateUsage]
    assert added == []
    assert removed == ["a"]


def test_prepare_prompt_matches_parser_contract_and_keeps_strict_validation(
    tmp_path: Path,
) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [
            ("2026-12-13", "f-11111111", "task:t-1", "Verify JSON schema before publishing"),
            ("2026-12-14", "f-22222222", "review:r-2", "Schema verification caught field mismatch"),
        ],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None
    prompt = prepared.prompt

    # Prompt specifies exact top-level envelope and single canonical format per action.
    assert (
        f'{{"bot":"{bot.id}","scope":"{scope}",'
        f'"expected_methods_sha":"{prepared.snapshot.methods_sha}",'
        f'"expected_logs_sha":"{prepared.snapshot.project_logs_sha}","proposals":[...]}}'
    ) in prompt
    assert f'"sources":["{scope}/<fact_id>"]' in prompt
    assert f'"sources":["{scope}/<fact_id_1>","{scope}/<fact_id_2>"]' in prompt
    assert '{"scope":' not in prompt
    assert '"action":"keep_in_log"' in prompt
    assert '"action":"promote","text":"' in prompt
    assert '"action":"retract","method_id":"m-xxxxxxxx"' in prompt
    assert "不要把 `[src:...]` 放进 `sources`" in prompt
    assert "切勿为了凑数机械提炼" in prompt
    assert "项目日志保留与可迁移方法严格分开" in prompt

    # Payloads following the prompt's minimal structures pass validation cleanly;
    # the previously observed malformed promote shape remains strictly rejected.
    result = finish_specialist_dream(
        bot,
        prepared,
        _envelope(
            prepared,
            [
                {
                    "action": "promote",
                    "title": "Schema check",
                    "method": "Verify JSON schema before publishing",
                    "applicability": "Structured tool outputs",
                    "evidence": "multi-source:t1-r2",
                    "sources": ["src:task:t-1", "src:review:r-2"],
                    "observation_ids": ["f-11111111", "f-22222222"],
                },
                {
                    "action": "promote",
                    "text": "Validate structured JSON outputs against the parser schema before release.",
                    "applicability": "Structured JSON tool outputs",
                    "evidence": "multi-source:t1-r2",
                    "sources": [f"{scope}/f-11111111", f"{scope}/f-22222222"],
                },
                {
                    "action": "keep_in_log",
                    "sources": [f"{scope}/f-11111111"],
                    "reason": "project-specific context stays in log",
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert result.status == "completed"
    assert result.promoted == 1
    assert result.kept_in_log == 1
    assert result.rejected == 1
    assert result.rejected_reasons == ("invalid_source_format",)

    # Retract minimal structure from prompt also round-trips cleanly.
    methods_raw = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    m_match = _METHOD_RE.search(methods_raw)
    assert m_match is not None
    method_id = m_match[2]
    log_path = bot.local_dir() / "projects" / scope / "logs" / "2026-12.md"
    write_file(
        log_path,
        (
            log_path.read_text(encoding="utf-8")
            + "- [2026-12-15] [f-33333333] [src:review:r-3] Automated contract gate supersedes manual check\n"
        ).encode("utf-8"),
    )
    prepared2 = prepare_specialist_dream(bot, scope, day="2026-12-15", data_root=data_root)
    assert prepared2 is not None
    result2 = finish_specialist_dream(
        bot,
        prepared2,
        _envelope(
            prepared2,
            [
                {
                    "action": "retract",
                    "method_id": method_id,
                    "reason": "outdated",
                    "evidence": "review:r-3",
                    "sources": [f"{scope}/f-33333333"],
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert result2.status == "completed"
    assert result2.retracted == 1
    assert result2.rejected == 0
