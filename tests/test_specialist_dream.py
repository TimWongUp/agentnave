"""Dedicated unit and integration tests for `agentnave.specialist_dream` (ADR-0153, ADR-0154)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from agentnave import specialist_dream
from agentnave.bots import STEWARD_BOT_ID, BotConfig, read_bots, resolve_within_dir
from agentnave.dream_ledger import RUNS_DIR, text_sha
from agentnave.memory import HISTORY_DIR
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


def _project_key(identity: str) -> str:
    return "p-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


@pytest.fixture(autouse=True)
def clear_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTNAVE_PREVIEW", raising=False)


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
    write_file(
        data_root / "bots.json",
        json.dumps(
            {"version": 3, "root": str(bots_root), "bots": bots_payload},
            ensure_ascii=False,
        ).encode("utf-8"),
    )
    doc = read_bots(data_root)
    assert doc is not None
    bots = {b.id: b for b in doc.bots}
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
    prepared: PreparedSpecialistDream,
    proposals: list[object],
    *,
    digests: list[object] | None = None,
) -> dict[str, object]:
    doc: dict[str, object] = {
        "bot": prepared.bot_id,
        "scope": prepared.scope,
        "expected_methods_sha": prepared.snapshot.methods_sha,
        "expected_logs_sha": prepared.snapshot.project_logs_sha,
        "proposals": proposals,
    }
    if digests is not None:
        doc["digests"] = digests
    return doc


def _read_history(data_root: Path, bot_id: str) -> list[dict[str, object]]:
    path = resolve_within_dir(data_root, HISTORY_DIR, f"bot-{bot_id}.jsonl")
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _read_run_record(data_root: Path, run_id: str | None) -> dict[str, object]:
    assert run_id is not None
    path = data_root / DREAMS_DIR / RUNS_DIR / f"{run_id}.json"
    assert path.is_file()
    return json.loads(path.read_text(encoding="utf-8"))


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
    _seed_project(bots["video"], "/repos/empty/.git", "/repos/empty", [])
    legacy_bot = BotConfig(id="legacy", description="Legacy bot")

    planned = plan_specialist_dreams([*bots.values(), legacy_bot], day=DAY, data_root=data_root)
    assert planned == [{"bot": "designer", "scope": scope_a}]
    assert list_pending_scopes(bots[STEWARD_BOT_ID], data_root=data_root) == []
    assert list_pending_scopes(legacy_bot, data_root=data_root) == []


def test_single_source_promotes_natural_markdown_and_writes_run_record(tmp_path: Path) -> None:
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
        [("2026-12-13", "f-aaaa1111", "task:t-1", "Run contract checks before UI export")],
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
    assert "f-aaaa1111" in prepared.prompt
    assert "同项目既有观察" not in prepared.prompt
    assert "经多次验证" not in prepared.prompt
    assert "现有跨项目方法" in prepared.prompt

    # Single trusted observation with natural Chinese reason (no ASCII evidence prefix!) promotes.
    model_json = json.dumps(
        _envelope(
            prepared,
            [
                {
                    "action": "promote",
                    "section": "导出与契约",
                    "text": "导出 UI 资产前先跑契约检查，提前拦住字段回归",
                    "applicability": "带 Schema 契约的前端资产导出",
                    "reason": "单次真实任务已确认该检查能跨项目防止导出回归",
                    "sources": [f"{scope_a}/f-aaaa1111"],
                }
            ],
            digests=[{"source": f"{scope_a}/f-aaaa1111", "summary": "确认导出前契约检查有效"}],
        ),
        ensure_ascii=False,
    )
    result = finish_specialist_dream(
        bot, prepared, f"```json\n{model_json}\n```", data_root=data_root, now=NOW
    )
    assert result.status == "completed"
    assert result.promoted == 1
    assert result.rejected == 0
    assert result.run_id is not None

    # methods.md is clean natural Markdown without [m-xxxxxxxx] [from:...] [evidence:...] brackets.
    methods_content = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    assert "## 导出与契约\n" in methods_content
    assert (
        "- 导出 UI 资产前先跑契约检查，提前拦住字段回归（适用：带 Schema 契约的前端资产导出） "
        "[2026-12-14]\n"
    ) in methods_content
    assert "[m-" not in methods_content
    assert "[from:" not in methods_content
    assert "[evidence:" not in methods_content

    # Structured run record under dreams/runs/<run_id>.json
    rec = _read_run_record(data_root, result.run_id)
    assert rec["version"] == 1
    assert rec["run_id"] == result.run_id
    assert rec["scope"] == scope_a
    assert rec["bot"] == bot.id
    assert rec["day"] == DAY
    assert rec["status"] == "completed"
    assert rec["undone"] is False
    assert rec["sources"] == ["f-aaaa1111@task:t-1"]
    assert rec["digests"] == [
        {"source": f"{scope_a}/f-aaaa1111", "summary": "确认导出前契约检查有效"}
    ]
    assert rec["applied"] == [
        {
            "page": "methods.md",
            "action": "promote",
            "old_text": None,
            "new_text": (
                "- 导出 UI 资产前先跑契约检查，提前拦住字段回归（适用：带 Schema 契约的前端资产导出） "
                "[2026-12-14]"
            ),
            "prev_line": None,
            "reason": "单次真实任务已确认该检查能跨项目防止导出回归",
            "refs": [f"{scope_a}/f-aaaa1111"],
            "created_section": "导出与契约",
            "created_section_blank": False,
        }
    ]
    assert rec["unapplied"] == []
    assert rec["files"] == [
        {"file": "methods.md", "before": text_sha(""), "after": text_sha(methods_content)}
    ]
    if os.name != "nt":
        runs_dir = data_root / DREAMS_DIR / RUNS_DIR
        assert stat.S_IMODE(runs_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((runs_dir / f"{result.run_id}.json").stat().st_mode) == 0o600

    # History recorded once; raw log, general memory, and skill untouched.
    history = _read_history(data_root, bot.id)
    assert len(history) == 1
    assert history[0]["by"] == f"dream:{DAY}:{scope_a}"
    assert history[0]["file"] == f"bots/{bot.id}/methods.md"
    assert raw_log.read_bytes() == raw_log_before
    assert profile_path.read_text(encoding="utf-8") == "- [stated] Tim [2026-12-01]\n"
    assert skill_path.read_text(encoding="utf-8") == "# Skill\nKeep untouched\n"

    # Shared diary contains only scope, source ids, and outcome — NEVER body text or paths.
    diary = (data_root / DREAMS_DIR / f"{DAY}.md").read_text(encoding="utf-8")
    assert scope_a in diary
    assert "f-aaaa1111@task:t-1" in diary
    assert "契约检查" not in diary
    assert "/repos/alpha" not in diary

    assert list_pending_scopes(bot, data_root=data_root) == [scope_b]
    assert prepare_specialist_dream(bot, scope_a, day=DAY, data_root=data_root) is None


def test_rejects_leaks_secrets_untrusted_origins_and_records_unapplied(tmp_path: Path) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/secret-alpha/.git",
        "/repos/secret-alpha",
        [
            ("2026-12-12", "f-11111111", "task:t-1", "Observation one"),
            ("2026-12-13", "f-33333333", "brief:b-1", "Boss brief should not be trusted"),
        ],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    proposals: list[object] = [
        # 1. Missing reason
        {
            "action": "promote",
            "text": "Missing reason method",
            "sources": [f"{scope}/f-11111111"],
            "reason": "   ",
        },
        # 2. Project root leak in text
        {
            "action": "promote",
            "text": "Always check /repos/secret-alpha before releasing",
            "sources": [f"{scope}/f-11111111"],
            "reason": "Valid reason",
        },
        # 3. Project leak in section title
        {
            "action": "promote",
            "section": "Checks for /repos/secret-alpha",
            "text": "Clean method body",
            "sources": [f"{scope}/f-11111111"],
            "reason": "Valid reason",
        },
        # 4. Local absolute path leak in reason
        {
            "action": "promote",
            "text": "Clean method body two",
            "sources": [f"{scope}/f-11111111"],
            "reason": "Observed in /Users/alice/private/repo",
        },
        # 5. Secret credential leak in text
        {
            "action": "promote",
            "text": "Use api_key=sk-1234567890abcdef when testing",
            "sources": [f"{scope}/f-11111111"],
            "reason": "API testing",
        },
        # 6. Untrusted origin source (brief:b-1)
        {
            "action": "promote",
            "text": "Follow boss brief preference",
            "sources": [f"{scope}/f-33333333"],
            "reason": "From brief",
        },
        # 7. Unsupported action trying to touch general memory
        {"action": "write_general", "text": "- [stated] hacked"},
        # 8. Valid keep_in_log
        {
            "action": "keep_in_log",
            "sources": [f"{scope}/f-11111111"],
            "reason": "project-only detail",
        },
    ]
    result = finish_specialist_dream(
        bot,
        prepared,
        _envelope(
            prepared,
            proposals,
            digests=[{"source": f"{scope}/f-11111111", "summary": "Path /Users/alice/leak"}],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert result.status == "skipped"
    assert result.promoted == 0
    assert result.kept_in_log == 1
    assert result.rejected == 7
    assert "missing_reason" in result.rejected_reasons
    assert result.rejected_reasons.count("project_leak_detected") == 3
    assert "secret_detected" in result.rejected_reasons
    assert "untrusted_origin_source" in result.rejected_reasons
    assert "unsupported_action" in result.rejected_reasons
    assert not (bot.local_dir() / "methods.md").exists()
    assert _read_history(data_root, bot.id) == []

    # Run record preserves every reject_reason and redacts secrets & leaky digests.
    rec = _read_run_record(data_root, result.run_id)
    assert rec["digests"] == [
        {"source": f"{scope}/f-11111111", "summary": "（摘要疑似含敏感或项目私有信息，已丢弃）"}
    ]
    raw_unapplied = rec["unapplied"]
    assert isinstance(raw_unapplied, list)
    unapplied = cast(list[dict[str, object]], raw_unapplied)
    assert len(unapplied) == 7
    assert all(item["adoptable"] is False for item in unapplied)
    reasons = [item["reject_reason"] for item in unapplied]
    assert "missing_reason" in reasons
    assert "secret_detected" in reasons
    assert "untrusted_origin_source" in reasons
    assert "unsupported_action" in reasons
    assert "sk-1234567890abcdef" not in json.dumps(rec, ensure_ascii=False)


def test_format_errors_never_consume_observations(tmp_path: Path) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-11111111", "task:t-1", "Validate JSON schema before publishing")],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    # 1. Non-JSON output -> failed, observation NOT consumed.
    bad_json = finish_specialist_dream(
        bot, prepared, "not valid json", data_root=data_root, now=NOW
    )
    assert bad_json.status == "failed"
    assert list_pending_scopes(bot, data_root=data_root) == [scope]

    # 2. Malformed promote shape (missing required string `text`) -> failed, NOT consumed.
    bad_shape = finish_specialist_dream(
        bot,
        prepared,
        _envelope(
            prepared,
            [
                {
                    "action": "promote",
                    "title": "Schema check",
                    "method": "Validate JSON schema before publishing",
                    "sources": [f"{scope}/f-11111111"],
                    "reason": "Good rule",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert bad_shape.status == "failed"
    assert "invalid_proposal_format:invalid_text_type" in bad_shape.summary
    assert list_pending_scopes(bot, data_root=data_root) == [scope]
    assert not (bot.local_dir() / "methods.md").exists()

    # 3. Non-dict proposal item -> failed, NOT consumed.
    bad_item = finish_specialist_dream(
        bot,
        prepared,
        _envelope(prepared, ["not-a-dict"]),
        data_root=data_root,
        now=NOW,
    )
    assert bad_item.status == "failed"
    assert list_pending_scopes(bot, data_root=data_root) == [scope]

    # 4. Retry with valid payload succeeds cleanly!
    ok = finish_specialist_dream(
        bot,
        prepared,
        _envelope(
            prepared,
            [
                {
                    "action": "promote",
                    "text": "发布前先校验结构化 JSON 输出是否符合解析契约",
                    "reason": "避免跨端字段不匹配",
                    "sources": [f"{scope}/f-11111111"],
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert ok.status == "completed"
    assert ok.promoted == 1
    assert list_pending_scopes(bot, data_root=data_root) == []


def test_incremental_prompt_feeds_only_new_observations_and_mixed_methods_edit(
    tmp_path: Path,
) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    legacy_line_1 = (
        "- [2026-12-10] [m-1111aaaa] [from:p-a/f-1] [evidence:ci:1] Keep untouched legacy line"
    )
    legacy_line_2 = (
        "- [2026-12-11] [m-2222bbbb] [from:p-a/f-2] [evidence:review:2] Old SVG check to replace"
    )
    natural_line_3 = "- Natural method to retract [2026-12-12]"
    write_file(
        bot.local_dir() / "methods.md",
        f"{legacy_line_1}\n{legacy_line_2}\n## 图标\n{natural_line_3}\n".encode(),
    )

    # Day 1: consume f-11111111 via keep_in_log
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-12", "f-11111111", "task:t-1", "OLD_CONSUMED_OBSERVATION_TEXT")],
    )
    p1 = prepare_specialist_dream(bot, scope, day="2026-12-12", data_root=data_root)
    assert p1 is not None
    assert "OLD_CONSUMED_OBSERVATION_TEXT" in p1.prompt
    assert "[M01] Keep untouched legacy line [2026-12-10]" in p1.prompt
    assert "[M02] Old SVG check to replace [2026-12-11]" in p1.prompt
    assert "[M03] Natural method to retract [2026-12-12]" in p1.prompt
    assert "[m-1111aaaa]" not in p1.prompt
    r1 = finish_specialist_dream(
        bot,
        p1,
        _envelope(p1, [{"action": "keep_in_log", "sources": [f"{scope}/f-11111111"]}]),
        data_root=data_root,
        now=NOW,
    )
    assert r1.status == "skipped"

    # Day 2: new observation arrives -> prompt MUST contain ONLY the new observation, NOT old one!
    log_path = bot.local_dir() / "projects" / scope / "logs" / "2026-12.md"
    write_file(
        log_path,
        (
            log_path.read_text(encoding="utf-8")
            + "- [2026-12-14] [f-22222222] [src:review:r-2] NEW_PENDING_OBSERVATION_TEXT\n"
        ).encode("utf-8"),
    )
    p2 = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert p2 is not None
    assert "NEW_PENDING_OBSERVATION_TEXT" in p2.prompt
    assert "OLD_CONSUMED_OBSERVATION_TEXT" not in p2.prompt

    # Replace M02 (legacy line -> natural line), retract M03 (natural line), reject conflicting edit
    # on M02, and reject mismatched old_text on M01; M01 MUST remain byte-for-byte untouched!
    r2 = finish_specialist_dream(
        bot,
        p2,
        _envelope(
            p2,
            [
                {
                    "action": "promote",
                    "target": "M02",
                    "old_text": "Old SVG check to replace",
                    "text": "Updated SVG viewBox and stroke check",
                    "reason": "补充描边宽度检查",
                    "sources": [f"{scope}/f-22222222"],
                },
                # Conflicting second edit on same M02 -> rejected
                {
                    "action": "retract",
                    "target": "M02",
                    "old_text": "Old SVG check to replace",
                    "reason": "重复操作应被拒",
                    "sources": [f"{scope}/f-22222222"],
                },
                # Mismatched old_text on M01 -> rejected
                {
                    "action": "retract",
                    "target": "M01",
                    "old_text": "Wrong text for M01",
                    "reason": "文本不匹配应被拒",
                    "sources": [f"{scope}/f-22222222"],
                },
                # Valid retract of M03
                {
                    "action": "retract",
                    "target": "M03",
                    "old_text": "Natural method to retract",
                    "reason": "已由自动化脚本覆盖",
                    "sources": [f"{scope}/f-22222222"],
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert r2.status == "completed"
    assert r2.replaced == 1
    assert r2.retracted == 1
    assert r2.rejected == 2
    assert "conflicting_method_edit" in r2.rejected_reasons
    assert "target_text_mismatch" in r2.rejected_reasons

    after = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    # Untouched legacy line 1 is preserved byte-for-byte!
    assert legacy_line_1 in after
    # Replaced line 2 is now natural Markdown!
    assert "m-2222bbbb" not in after
    assert "- Updated SVG viewBox and stroke check [2026-12-14]" in after
    # Retracted line 3 is gone!
    assert "Natural method to retract" not in after

    # Day 3: retract legacy M01 via legacy method_id compatibility
    write_file(
        log_path,
        (
            log_path.read_text(encoding="utf-8")
            + "- [2026-12-15] [f-33333333] [src:audit:a-1] Legacy check retired\n"
        ).encode("utf-8"),
    )
    p3 = prepare_specialist_dream(bot, scope, day="2026-12-15", data_root=data_root)
    assert p3 is not None
    r3 = finish_specialist_dream(
        bot,
        p3,
        _envelope(
            p3,
            [
                {
                    "action": "retract",
                    "method_id": "m-1111aaaa",
                    "reason": "旧方法已过时",
                    "sources": [f"{scope}/f-33333333"],
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert r3.status == "completed"
    assert r3.retracted == 1
    assert legacy_line_1 not in (bot.local_dir() / "methods.md").read_text(encoding="utf-8")


def test_dedup_and_replace_collision_preserve_existing_method(tmp_path: Path) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-11111111", "task:t-1", "Obs A")],
    )
    prep = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep is not None
    done = finish_specialist_dream(
        bot,
        prep,
        _envelope(
            prep,
            [
                {
                    "action": "promote",
                    "text": "Method Alpha",
                    "applicability": "UI schema exports",
                    "reason": "可复用检查",
                    "sources": [f"{scope}/f-11111111"],
                },
                # Duplicate in same batch (case-insensitive normalized)
                {
                    "action": "promote",
                    "text": "  method   alpha  ",
                    "applicability": "UI schema exports",
                    "reason": "重复项",
                    "sources": [f"{scope}/f-11111111"],
                },
                {
                    "action": "promote",
                    "text": "Method Beta",
                    "applicability": "CLI builds",
                    "reason": "CLI 构建通用方法",
                    "sources": [f"{scope}/f-11111111"],
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert done.status == "completed"
    assert done.promoted == 2
    assert done.duplicates == 1
    methods_content = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    assert "Method Alpha（适用：UI schema exports）" in methods_content
    assert "Method Beta（适用：CLI builds）" in methods_content

    # Attempt to replace M01 (Alpha) with Beta's exact text -> duplicate, Alpha MUST NOT be deleted.
    _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [
            ("2026-12-13", "f-11111111", "task:t-1", "Obs A"),
            ("2026-12-14", "f-33333333", "task:t-3", "Obs C"),
        ],
    )
    prep2 = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep2 is not None
    res2 = finish_specialist_dream(
        bot,
        prep2,
        _envelope(
            prep2,
            [
                {
                    "action": "promote",
                    "target": "M01",
                    "old_text": "Method Alpha（适用：UI schema exports）",
                    "text": "Method Beta",
                    "applicability": "CLI builds",
                    "reason": "冲突替换测试",
                    "sources": [f"{scope}/f-33333333"],
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert res2.duplicates == 1
    assert res2.replaced == 0
    assert "Method Alpha（适用：UI schema exports）" in (bot.local_dir() / "methods.md").read_text(
        encoding="utf-8"
    )


def test_cross_bot_scope_mismatch_and_concurrent_conflicts(tmp_path: Path) -> None:
    data_root, _, bots = _make_v3_env(tmp_path, ("designer", "video"))
    designer, video = bots["designer"], bots["video"]
    scope = _seed_project(
        designer,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-12", "f-11111111", "task:t-1", "Obs 1")],
    )
    prepared = prepare_specialist_dream(designer, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    wrong_bot = finish_specialist_dream(
        video, prepared, _envelope(prepared, []), data_root=data_root, now=NOW
    )
    assert wrong_bot.status == "failed"

    bad_sha_payload = _envelope(prepared, [])
    bad_sha_payload["expected_methods_sha"] = "0" * 64
    bad_sha = finish_specialist_dream(
        designer, prepared, bad_sha_payload, data_root=data_root, now=NOW
    )
    assert bad_sha.status == "failed"

    methods_path = designer.local_dir() / "methods.md"
    write_file(methods_path, b"- Concurrent edit [2026-12-14]\n")
    conflict = finish_specialist_dream(
        designer,
        prepared,
        _envelope(
            prepared,
            [
                {
                    "action": "promote",
                    "text": "Should not overwrite concurrent edit.",
                    "sources": [f"{scope}/f-11111111"],
                    "reason": "Valid reason",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert conflict.status == "conflict"
    assert "Concurrent edit" in methods_path.read_text(encoding="utf-8")
    assert list_pending_scopes(designer, data_root=data_root) == [scope]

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
        [("2026-12-12", "f-aaaa1111", "task:t-1", "Obs 1")],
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
                "sources": [f"{scope}/f-aaaa1111"],
                "reason": "Reusable release check",
            }
        ],
    )
    with pytest.raises(RuntimeError, match="simulated crash"):
        finish_specialist_dream(
            bot, prepared, payload, data_root=data_root, now=NOW, _fault_hook=_crash
        )

    methods_before = (bot.local_dir() / "methods.md").read_text(encoding="utf-8")
    assert "Check deterministic build outputs before packaging." in methods_before
    assert list_pending_scopes(bot, data_root=data_root) == [scope]

    recovered = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    assert recovered is not None
    assert recovered.status == "completed"
    assert recovered.recovered is True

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
    assert not (data_root / DREAMS_DIR / RUNS_DIR).exists()

    monkeypatch.delenv("AGENTNAVE_PREVIEW")
    done = finish_specialist_dream(
        bot,
        prepared,
        _envelope(prepared, [{"action": "keep_in_log", "sources": [f"{scope}/f-11111111"]}]),
        data_root=data_root,
        now=NOW,
    )
    append_specialist_diary(data_root, DAY, done)
    diary_lines = (data_root / DREAMS_DIR / f"{DAY}.md").read_text(encoding="utf-8").splitlines()
    assert diary_lines.count(format_specialist_diary_line(done)) == 1
    assert specialist_dream._is_preview() is False  # pyright: ignore[reportPrivateUsage]


def test_specialist_line_diff_handles_duplicate_lines() -> None:
    added, removed = specialist_dream._line_diff("a\na\n", "a\n")  # pyright: ignore[reportPrivateUsage]
    assert added == []
    assert removed == ["a"]


def test_undo_specialist_dream_reverts_methods_keeps_consumed_observations_and_detects_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.specialist_dream import undo_specialist_dream

    data_root, _, bots = _make_v3_env(tmp_path, ("designer",))
    bot = bots["designer"]
    methods_path = bot.local_dir() / "methods.md"
    initial_methods = (
        "# Methods\n- Old spacing rule [2026-12-01]\n- Outdated grid rule [2026-12-02]\n"
    )
    write_file(methods_path, initial_methods.encode("utf-8"))
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-11111111", "task:t-1", "Prefer 8px grid and drop legacy rule")],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None
    done = finish_specialist_dream(
        bot,
        prepared,
        _envelope(
            prepared,
            [
                {
                    "action": "promote",
                    "target": "M01",
                    "old_text": "Old spacing rule",
                    "text": "Use 8px spacing tokens consistently.",
                    "sources": [f"{scope}/f-11111111"],
                    "reason": "Verified across layouts",
                },
                {
                    "action": "retract",
                    "target": "M02",
                    "old_text": "Outdated grid rule",
                    "sources": [f"{scope}/f-11111111"],
                    "reason": "Superseded",
                },
                {
                    "action": "promote",
                    "text": "Keep icon stroke widths uniform.",
                    "sources": [f"{scope}/f-11111111"],
                    "reason": "Reusable visual check",
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert done.status == "completed"
    assert done.run_id is not None
    assert list_pending_scopes(bot, data_root=data_root) == []

    # Mutating methods.md after dream causes conflict and leaves file untouched.
    after_dream = methods_path.read_text(encoding="utf-8")
    write_file(methods_path, (after_dream + "- Manual tweak\n").encode("utf-8"))
    conflict = undo_specialist_dream(data_root=data_root, run_id=done.run_id, now=NOW)
    assert conflict["status"] == "conflict"
    assert "Manual tweak" in methods_path.read_text(encoding="utf-8")

    # Restore exact post-dream file -> undo reverts cleanly, logs dream-undo, keeps consumed state.
    write_file(methods_path, after_dream.encode("utf-8"))
    undone = undo_specialist_dream(data_root=data_root, run_id=done.run_id, now=NOW)
    assert undone["status"] == "completed"
    assert methods_path.read_text(encoding="utf-8") == initial_methods
    assert list_pending_scopes(bot, data_root=data_root) == []

    history = _read_history(data_root, bot.id)
    assert any(entry.get("by") == f"dream-undo:{done.run_id}" for entry in history)
    run_rec = json.loads(
        (data_root / DREAMS_DIR / RUNS_DIR / f"{done.run_id}.json").read_text(encoding="utf-8")
    )
    assert run_rec["undone"] is True
    assert isinstance(run_rec["undone_at"], str)

    # Preview mode refuses undo.
    monkeypatch.setenv("AGENTNAVE_PREVIEW", "1")
    with pytest.raises(ValueError, match="Preview"):
        undo_specialist_dream(data_root=data_root, run_id=done.run_id, now=NOW)


def _seed_subpages(tmp_path: Path) -> tuple[Path, BotConfig, str, Path]:
    data, _, bots = _make_v3_env(tmp_path)
    bot = bots["designer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-12", "f-aaaa1111", "task:t-1", "Review method updates")],
    )
    directory = bot.local_dir() / "methods"
    directory.mkdir()
    (directory.parent / "methods.md").write_bytes(b"- Top method\n")
    (directory / "a.md").write_bytes(b"- Existing method [2026-12-11]\r\n- Keep me\r\n")
    (directory / "b.md").write_bytes(b"- Obsolete method\n- [stated] Protected\n")
    return data, bot, scope, directory


def test_subpage_dedup_replace_retire_and_undo(tmp_path: Path) -> None:
    data, bot, scope, directory = _seed_subpages(tmp_path)
    before = {p: p.read_bytes() for p in directory.iterdir()}
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data)
    assert prepared is not None
    assert [(m.ref, m.page) for m in prepared.snapshot.known_methods] == [
        ("M01", "methods.md"),
        ("M02", "methods/a.md"),
        ("M03", "methods/a.md"),
        ("M04", "methods/b.md"),
        ("M05", "methods/b.md"),
    ]
    assert "### methods/a.md\n- [M02] Existing method" in prepared.prompt
    evidence = {"reason": "Revised checks", "sources": [f"{scope}/f-aaaa1111"]}
    result = finish_specialist_dream(
        bot,
        prepared,
        _envelope(
            prepared,
            [
                {**evidence, "action": "promote", "text": "existing METHOD"},
                {
                    **evidence,
                    "action": "replace",
                    "target": "M02",
                    "old_text": "Existing method",
                    "text": "Check fixtures",
                },
                {**evidence, "action": "retire", "target": "M04", "old_text": "Obsolete method"},
                {
                    **evidence,
                    "action": "retract",
                    "target": "M05",
                    "old_text": "[stated] Protected",
                },
                {
                    **evidence,
                    "action": "split",
                    "targets": [{"target": "M03", "old_text": "Keep me"}],
                    "subpage": "methods/other.md",
                    "description": "More checks",
                },
                {
                    **evidence,
                    "action": "retire",
                    "target": "M03",
                    "page": "../escape.md",
                    "old_text": "Keep me",
                },
                {
                    **evidence,
                    "action": "retire",
                    "target": "../methods/a.md",
                    "old_text": "Keep me",
                },
            ],
        ),
        data_root=data,
        now=NOW,
    )
    assert result.status == "completed" and result.run_id
    assert (result.duplicates, result.replaced, result.retracted, result.promoted) == (1, 1, 1, 0)
    assert set(result.rejected_reasons) == {
        "cannot_split_subpage",
        "protected_stated_method",
        "invalid_target_method",
        "invalid_method_page",
    }
    assert (directory.parent / "methods.md").read_bytes() == b"- Top method\n"
    assert not (directory / "other.md").exists()
    assert (directory / "a.md").read_bytes() == b"- Check fixtures [2026-12-14]\r\n- Keep me\r\n"
    assert (directory / "b.md").read_bytes() == b"- [stated] Protected\n"
    assert {h["file"] for h in _read_history(data, bot.id)} == {
        "bots/designer/methods/a.md",
        "bots/designer/methods/b.md",
    }
    record = _read_run_record(data, result.run_id)
    assert {op["page"] for op in cast(list[dict[str, object]], record["applied"])} == {
        "methods/a.md",
        "methods/b.md",
    }
    undo = specialist_dream.undo_specialist_dream(data_root=data, run_id=result.run_id, now=NOW)
    assert undo["status"] == "completed"
    assert {p: p.read_bytes() for p in directory.iterdir()} == before


def test_late_subpage_edit_rolls_back_earlier_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, bot, scope, directory = _seed_subpages(tmp_path)
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data)
    assert prepared
    first = directory / "a.md"
    second = directory / "b.md"
    original = first.read_bytes()

    def concurrent_edit(path: Path, body: bytes) -> None:
        write_file(path, body)
        if path == first and body != original:
            second.write_bytes(b"external edit\n")

    monkeypatch.setattr(specialist_dream, "write_file", concurrent_edit)
    evidence = {"reason": "Outdated", "sources": [f"{scope}/f-aaaa1111"]}
    payload = _envelope(
        prepared,
        [
            {**evidence, "action": "retract", "target": "M02", "old_text": "Existing method"},
            {**evidence, "action": "retract", "target": "M04", "old_text": "Obsolete method"},
        ],
    )
    result = finish_specialist_dream(bot, prepared, payload, data_root=data, now=NOW)
    assert result.status == "conflict"
    assert first.read_bytes() == original
    assert second.read_bytes() == b"external edit\n"
    assert list_pending_scopes(bot, data_root=data) == [scope]
    assert not _read_history(data, bot.id)


def test_subpage_snapshot_conflict_and_recovery(tmp_path: Path) -> None:
    data, bot, scope, directory = _seed_subpages(tmp_path)
    (directory.parent / "methods.md").unlink()
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data)
    assert prepared is not None
    payload = _envelope(
        prepared,
        [
            {
                "action": "promote",
                "target": "M01",
                "old_text": "Existing method",
                "text": "New method",
                "reason": "New evidence",
                "sources": [f"{scope}/f-aaaa1111"],
            }
        ],
    )
    sub = directory / "a.md"
    original = sub.read_bytes()
    sub.write_bytes(original + b"external edit\r\n")
    result = finish_specialist_dream(bot, prepared, payload, data_root=data, now=NOW)
    assert result.status == "conflict"
    assert sub.read_bytes() == original + b"external edit\r\n"
    assert list_pending_scopes(bot, data_root=data) == [scope]
    sub.write_bytes(original)

    def crash(stage: str) -> None:
        if stage == "after_methods_write":
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        finish_specialist_dream(bot, prepared, payload, data_root=data, now=NOW, _fault_hook=crash)
    recovered = reconcile_specialist_dream(bot, scope, data_root=data, now=NOW)
    assert recovered and recovered.recovered and recovered.run_id
    assert list_pending_scopes(bot, data_root=data) == []
    assert b"New method" in sub.read_bytes()
    assert len(_read_history(data, bot.id)) == 1
    assert (
        specialist_dream.undo_specialist_dream(data_root=data, run_id=recovered.run_id, now=NOW)[
            "status"
        ]
        == "completed"
    )
    assert sub.read_bytes() == original
    assert not (directory.parent / "methods.md").exists()


def test_subpage_discovery_ignores_nested_hidden_and_uppercase(tmp_path: Path) -> None:
    data, bot, scope, directory = _seed_subpages(tmp_path)
    (directory / "nested").mkdir()
    for name in ("nested/c.md", ".hidden.md", "upper.MD"):
        (directory / name).write_bytes(b"- Invisible method\n")
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data)
    assert prepared and "Invisible method" not in prepared.prompt


def test_subpage_symlink_is_never_followed(tmp_path: Path) -> None:
    data, bot, scope, directory = _seed_subpages(tmp_path)
    external = tmp_path / "outside.md"
    external.write_bytes(b"- Outside method\n")
    try:
        (directory / "link.md").symlink_to(external)
    except OSError:
        pytest.skip("Creating symlinks is unavailable")
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data)
    assert prepared and "Outside method" not in prepared.prompt
    (directory / "a.md").unlink()
    (directory / "a.md").symlink_to(external)
    payload = _envelope(
        prepared,
        [
            {
                "action": "retract",
                "target": "M02",
                "old_text": "Existing method",
                "reason": "Outdated",
                "sources": [f"{scope}/f-aaaa1111"],
            }
        ],
    )
    assert (
        finish_specialist_dream(bot, prepared, payload, data_root=data, now=NOW).status
        == "conflict"
    )
    assert external.read_bytes() == b"- Outside method\n"


def test_specialist_split_methods_and_safe_undo(tmp_path: Path) -> None:
    from agentnave.specialist_dream import METHODS_FILE, undo_specialist_dream

    data_root, _, bots = _make_v3_env(tmp_path)
    bot = bots["designer"]
    home = bot.local_dir()
    scope = _seed_project(
        bot,
        "git:example.com/repo",
        str(tmp_path / "repo"),
        [("2026-12-15", "f-aaaaaaaa", "task:t-1", "Split oversized methods")],
    )
    m1 = "- Run fast lint checks before slow tests [2026-12-10]"
    m2 = "- Keep cross-process fixtures in sync [2026-12-11]"
    filler = "\n".join(f"- Extra principle {i}: {'y' * 120}" for i in range(40))
    initial_methods = f"# Cross-project methods\n{m1}\n{m2}\n{filler}\n"
    methods_path = home / METHODS_FILE
    write_file(methods_path, initial_methods.encode("utf-8"))

    prep = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep is not None
    assert "methods/<slug>.md" in prep.prompt
    assert "4096" in prep.prompt

    # Invalid subpage paths (nested / wrong dir) are rejected, valid split lands.
    payload = _envelope(
        prep,
        digests=[{"source": f"{scope}/f-aaaaaaaa", "summary": "拆分超限方法"}],
        proposals=[
            {
                "action": "split",
                "subpage": "methods/a/b.md",
                "description": "非法三层",
                "targets": [{"target": "M01", "old_text": m1}],
                "reason": "测试越界",
            },
            {
                "action": "split",
                "subpage": "methods/testing.md",
                "description": "测试与契约校验方法",
                "targets": [
                    {"target": "M01", "old_text": m1},
                    {"target": "M02", "old_text": m2},
                ],
                "reason": "methods.md 超过 4096 字节，归类测试相关方法",
            },
        ],
    )
    done = finish_specialist_dream(bot, prep, json.dumps(payload), data_root=data_root, now=NOW)
    assert done.status == "completed"
    assert done.rejected == 1
    assert done.run_id is not None

    sub_path = home / "methods" / "testing.md"
    assert sub_path.is_file()
    sub_text = sub_path.read_text(encoding="utf-8")
    assert 'description: "测试与契约校验方法"' in sub_text
    assert m1 in sub_text and m2 in sub_text

    new_methods = methods_path.read_text(encoding="utf-8")
    assert "- methods/testing.md — 测试与契约校验方法" in new_methods
    assert m1 not in new_methods and m2 not in new_methods

    from typing import cast

    run_rec = _read_run_record(data_root, done.run_id)
    files_map = {str(f["file"]): f for f in cast(list[dict[str, object]], run_rec["files"])}
    assert files_map["methods/testing.md"]["before"] is None

    # Mutating subpage blocks undo with conflict.
    write_file(sub_path, (sub_text + "- Extra hand line\n").encode("utf-8"))
    conflict = undo_specialist_dream(data_root=data_root, run_id=done.run_id, now=NOW)
    assert conflict["status"] == "conflict"
    assert "methods/testing.md" in conflict["summary"]

    # Restore subpage -> undo succeeds and deletes created subpage.
    write_file(sub_path, sub_text.encode("utf-8"))
    undone = undo_specialist_dream(data_root=data_root, run_id=done.run_id, now=NOW)
    assert undone["status"] == "completed"
    assert methods_path.read_text(encoding="utf-8") == initial_methods
    assert not sub_path.exists()


def test_specialist_split_rollback_on_methods_failure_and_subpage_read_methods_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1/V1 + V2 + V20 + M6: subpages roll back if methods.md write fails, existing subpage
    duplicate lines survive undo, under-threshold split is rejected, and Python read_methods
    includes methods/*.md (skipping frontmatter) while methods_text injects only methods.md."""
    import agentnave.specialist_dream as sd
    from agentnave.specialist_dream import METHODS_FILE, undo_specialist_dream

    data_root, _, bots = _make_v3_env(tmp_path)
    bot = bots["designer"]
    home = bot.local_dir()
    scope = _seed_project(
        bot,
        "git:example.com/repo",
        str(tmp_path / "repo"),
        [("2026-12-15", "f-bbbbbbbb", "task:t-small", "观察")],
    )
    methods_path = home / METHODS_FILE
    methods_path.write_text(
        "# Cross-project methods\n- 短方法一条 [2026-12-15]\n", encoding="utf-8"
    )
    prep_small = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep_small is not None
    small_res = finish_specialist_dream(
        bot,
        prep_small,
        _envelope(
            prep_small,
            proposals=[
                {
                    "action": "split",
                    "subpage": "methods/small.md",
                    "description": "不应拆",
                    "targets": [{"target": "M01", "old_text": "短方法一条"}],
                    "reason": "未超限",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert "methods_not_oversized" in small_res.rejected_reasons
    assert not (home / "methods" / "small.md").exists()

    # Now make methods.md oversized and inject a failure before methods.md lands.
    m1 = "- 已有重复方法用于测试撤销保留 [2026-12-14]"
    m2 = "- 新增搬迁方法用于测试失败回滚 [2026-12-14]"
    filler = "\n".join(f"- 占位方法 {i:03d} " + ("x" * 60) for i in range(70))
    oversized = f"# Cross-project methods\n{m1}\n{m2}\n{filler}\n"
    methods_path.write_text(oversized, encoding="utf-8")
    _seed_project(
        bot,
        "git:example.com/repo",
        str(tmp_path / "repo"),
        [("2026-12-15", "f-cccccccc", "task:t-fail", "触发拆页")],
    )
    prep_fail = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep_fail is not None

    orig_commit = sd._commit_methods_with_checkpoint  # pyright: ignore[reportPrivateUsage]

    def boom_commit(**kwargs: object) -> str:
        raise ValueError("methods_changed_before_write")

    monkeypatch.setattr(sd, "_commit_methods_with_checkpoint", boom_commit)
    fail_res = finish_specialist_dream(
        bot,
        prep_fail,
        _envelope(
            prep_fail,
            proposals=[
                {
                    "action": "split",
                    "subpage": "methods/rollback.md",
                    "description": "失败回滚测试",
                    "targets": [{"target": "M01", "old_text": m1}],
                    "reason": "超限拆页",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert fail_res.status == "conflict"
    assert not (home / "methods" / "rollback.md").exists()
    assert methods_path.read_text(encoding="utf-8") == oversized

    # Restore commit and split into an existing subpage that already contains m1 (V2 + M6).
    monkeypatch.setattr(sd, "_commit_methods_with_checkpoint", orig_commit)
    sub_dir = home / "methods"
    sub_dir.mkdir(exist_ok=True)
    sub_path = sub_dir / "existing.md"
    orig_sub = f"---\ndescription: 已有子页\n---\n\n{m1}\n"
    sub_path.write_text(orig_sub, encoding="utf-8")
    prep_ok = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep_ok is not None

    ok_res = finish_specialist_dream(
        bot,
        prep_ok,
        _envelope(
            prep_ok,
            proposals=[
                {
                    "action": "split",
                    "subpage": "methods/existing.md",
                    "description": "已有子页",
                    "targets": [
                        {"target": "M01", "old_text": m1},
                        {"target": "M02", "old_text": m2},
                    ],
                    "reason": "归类到已有子页",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert ok_res.status == "completed"
    assert ok_res.run_id is not None

    # M6: Python read_methods includes subpage items with `file` and skips frontmatter;
    # methods_text does NOT inject subpage bodies.
    from agentnave import bot_projects

    _, all_methods = bot_projects.read_methods(bot)
    sub_items = [m for m in all_methods if m.get("file") == "methods/existing.md"]
    assert {m["text"] for m in sub_items} == {
        "已有重复方法用于测试撤销保留",
        "新增搬迁方法用于测试失败回滚",
    }
    injected = bot_projects.methods_text(bot, 4096)
    assert "methods/existing.md — 已有子页" in injected
    assert "新增搬迁方法用于测试失败回滚" not in injected

    # Undo restores methods.md and preserves pre-existing m1 in methods/existing.md!
    undone = undo_specialist_dream(data_root=data_root, run_id=ok_res.run_id, now=NOW)
    assert undone["status"] == "completed"
    assert methods_path.read_text(encoding="utf-8") == oversized
    assert sub_path.read_text(encoding="utf-8") == orig_sub

    # R2-10: Promoting into a brand-new section on a CRLF file undoes cleanly back to exact CRLF bytes!
    crlf_methods = "# Cross-project methods\r\n- 原有方法 [2026-12-10]\r\n"
    methods_path.write_bytes(crlf_methods.encode("utf-8"))
    _seed_project(
        bot,
        "git:example.com/repo",
        str(tmp_path / "repo"),
        [("2026-12-15", "f-dddddddd", "task:t-sec", "新建分组测试")],
    )
    prep_sec = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep_sec is not None
    sec_res = finish_specialist_dream(
        bot,
        prep_sec,
        _envelope(
            prep_sec,
            proposals=[
                {
                    "action": "promote",
                    "text": "跨平台测试要验证 CRLF 换行兼容",
                    "section": "跨平台",
                    "sources": [f"{scope}/f-dddddddd"],
                    "reason": "真实复现的换行符边界经验",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert sec_res.status == "completed"
    assert sec_res.run_id is not None
    assert "## 跨平台" in methods_path.read_text(encoding="utf-8")
    assert b"\n" not in methods_path.read_bytes().replace(b"\r\n", b"")
    sec_undo = undo_specialist_dream(data_root=data_root, run_id=sec_res.run_id, now=NOW)
    assert sec_undo["status"] == "completed"
    assert methods_path.read_bytes() == crlf_methods.encode("utf-8")

    # R3 Gemini + M3: same run creates a new section AND splits into a subpage -> undo cleans
    # BOTH `## 子页目录` and the newly created section without false SHA conflict!
    filler2 = "\n".join(f"- 扩展方法 {i:03d} " + ("b" * 60) for i in range(70))
    combo_before = f"# Cross-project methods\n- 待拆方法 [2026-12-10]\n{filler2}\n\n"
    methods_path.write_text(combo_before, encoding="utf-8")
    _seed_project(
        bot,
        "git:example.com/repo",
        str(tmp_path / "repo"),
        [("2026-12-15", "f-eeeeeeee", "task:t-combo", "同次新建分组与拆页")],
    )
    prep_combo = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep_combo is not None
    combo_res = finish_specialist_dream(
        bot,
        prep_combo,
        _envelope(
            prep_combo,
            proposals=[
                {
                    "action": "promote",
                    "text": "拆页后也要校验新建空标题撤销",
                    "section": "排障",
                    "sources": [f"{scope}/f-eeeeeeee"],
                    "reason": "新建分组与拆页并存场景",
                },
                {
                    "action": "split",
                    "subpage": "methods/combo.md",
                    "description": "组合拆页",
                    "targets": [{"target": "M01", "old_text": "- 待拆方法 [2026-12-10]"}],
                    "reason": "超限拆页",
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert combo_res.status == "completed"
    assert combo_res.run_id is not None
    combo_undo = undo_specialist_dream(data_root=data_root, run_id=combo_res.run_id, now=NOW)
    assert combo_undo["status"] == "completed"
    assert methods_path.read_text(encoding="utf-8") == combo_before
    assert not (home / "methods" / "combo.md").exists()


def test_subpage_noop_replace_and_concurrent_new_subpage_and_rollback_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import agentnave.specialist_dream as sd
    from agentnave.specialist_dream import undo_specialist_dream

    data_root, _, bots = _make_v3_env(tmp_path)
    bot = bots["designer"]
    home = bot.local_dir()
    methods_dir = home / "methods"
    methods_dir.mkdir(parents=True, exist_ok=True)
    (methods_dir / "a.md").write_text(
        "---\ndescription: A\n---\n- Existing method [2026-12-14]\n", encoding="utf-8"
    )
    (methods_dir / "b.md").write_text(
        "---\ndescription: B\n---\n- Old rule [2026-12-10]\n- Keep me [2026-12-10]\n",
        encoding="utf-8",
    )
    scope = _seed_project(
        bot,
        "git:example.com/repo",
        str(tmp_path / "repo"),
        [("2026-12-15", "f-11111111", "task:t-1", "子页测试")],
    )

    # F1 / V2: same-day identical replace on a.md + retract on b.md must undo cleanly.
    prep = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep is not None
    m_a0 = next(m for m in prep.snapshot.known_methods if m.page == "methods/a.md")
    m_b0 = next(
        m for m in prep.snapshot.known_methods if m.page == "methods/b.md" and "Old rule" in m.text
    )
    res = finish_specialist_dream(
        bot,
        prep,
        _envelope(
            prep,
            proposals=[
                {
                    "action": "promote",
                    "text": "Existing method",
                    "replaces": m_a0.ref,
                    "old_text": "Existing method",
                    "sources": [f"{scope}/f-11111111"],
                    "reason": "同日同文替换",
                },
                {
                    "action": "retract",
                    "target": m_b0.ref,
                    "old_text": "Old rule",
                    "sources": [f"{scope}/f-11111111"],
                    "reason": "撤回过时规则",
                },
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert res.status == "completed" and res.run_id is not None
    assert res.replaced == 1 and res.rejected == 0
    undone = undo_specialist_dream(data_root=data_root, run_id=res.run_id, now=NOW)
    assert undone["status"] == "completed"
    assert "Old rule" in (methods_dir / "b.md").read_text(encoding="utf-8")

    # F3: concurrently added subpage after prepare triggers concurrent_modification.
    _seed_project(
        bot,
        "git:example.com/repo",
        str(tmp_path / "repo"),
        [("2026-12-15", "f-22222222", "task:t-2", "并发新增子页")],
    )
    prep2 = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep2 is not None
    (methods_dir / "c.md").write_text("---\ndescription: C\n---\n- External\n", encoding="utf-8")
    res2 = finish_specialist_dream(
        bot, prep2, _envelope(prep2, proposals=[]), data_root=data_root, now=NOW
    )
    assert res2.status == "conflict"

    # F2 / V1: failed rollback must keep pending_commits so reconciliation sees divergence.
    (methods_dir / "c.md").unlink()
    prep3 = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep3 is not None
    m_a = next(m for m in prep3.snapshot.known_methods if m.page == "methods/a.md")
    m_b = next(m for m in prep3.snapshot.known_methods if m.page == "methods/b.md")
    orig_write = sd.write_file
    calls = 0

    def fail_second_and_rollback(path: Path, data: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            orig_write(path, data)
            return
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(sd, "write_file", fail_second_and_rollback)
        with pytest.raises(OSError, match="disk full"):
            finish_specialist_dream(
                bot,
                prep3,
                _envelope(
                    prep3,
                    proposals=[
                        {
                            "action": "retract",
                            "target": m_a.ref,
                            "old_text": "Existing method",
                            "sources": [f"{scope}/f-22222222"],
                            "reason": "撤回A",
                        },
                        {
                            "action": "retract",
                            "target": m_b.ref,
                            "old_text": "Old rule",
                            "sources": [f"{scope}/f-22222222"],
                            "reason": "撤回B",
                        },
                    ],
                ),
                data_root=data_root,
                now=NOW,
            )
    state_path = data_root / "dreams" / "specialist-state" / f"{bot.id}.json"
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert scope in saved.get("pending_commits", {})


def test_reconcile_diverged_partial_write_abandons_checkpoint_and_unblocks_future_dreams(
    tmp_path: Path,
) -> None:
    """Interrupted write followed by an external edit must not wedge the (bot, scope) forever."""
    data_root, _, bots = _make_v3_env(tmp_path, ("reviewer",))
    bot = bots["reviewer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-aaaa1111", "task:t-1", "Check build outputs before packaging.")],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    def _crash(stage: str) -> None:
        if stage == "after_methods_write":
            raise RuntimeError("simulated crash after methods write")

    payload = _envelope(
        prepared,
        [
            {
                "action": "promote",
                "text": "Check deterministic build outputs before packaging.",
                "sources": [f"{scope}/f-aaaa1111"],
                "reason": "Reusable release check",
            }
        ],
    )
    with pytest.raises(RuntimeError, match="simulated crash"):
        finish_specialist_dream(
            bot, prepared, payload, data_root=data_root, now=NOW, _fault_hook=_crash
        )

    # Another project or the user edits that line before reconciliation runs.
    methods_path = bot.local_dir() / "methods.md"
    user_edited = methods_path.read_text(encoding="utf-8").replace(
        "Check deterministic build outputs before packaging.",
        "User-edited release check kept verbatim.",
    )
    methods_path.write_text(user_edited, encoding="utf-8")

    # Three consecutive reconciliations must not repeat the same conflict forever:
    # the first records the divergence and drops the stale checkpoint; later ones see clean state.
    first = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    second = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    third = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)

    assert first is not None and first.status == "conflict"
    assert "partial_write_diverged" in first.summary
    assert second is None and third is None
    # User/other-project content is untouched.
    assert methods_path.read_text(encoding="utf-8") == user_edited
    # No fabricated bot-change history entry.
    assert _read_history(data_root, bot.id) == []
    # Pending checkpoint cleared, and the observation was NOT falsely marked consumed.
    state_path = data_root / "dreams" / "specialist-state" / f"{bot.id}.json"
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert scope not in saved.get("pending_commits", {})
    assert saved.get("scopes", {}).get(scope, {}).get("consumed_facts", {}) == {}
    # An auditable conflict run record exists with applied=[] and the abandoned proposal in unapplied.
    assert first.run_id is not None
    run_file = data_root / "dreams" / "runs" / f"{first.run_id}.json"
    assert run_file.is_file()
    record = json.loads(run_file.read_text(encoding="utf-8"))
    assert record["status"] == "conflict"
    assert record["applied"] == []
    assert len(record["unapplied"]) == 1
    assert record["unapplied"][0]["reject_reason"] == "partial_write_diverged"

    # Subsequent dreaming for the same (bot, scope) works normally on top of the user's edit.
    next_prep = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert next_prep is not None
    next_res = finish_specialist_dream(
        bot,
        next_prep,
        _envelope(
            next_prep,
            [
                {
                    "action": "promote",
                    "text": "Verify artifact checksums after packaging.",
                    "sources": [f"{scope}/f-aaaa1111"],
                    "reason": "Follow-up release check",
                }
            ],
        ),
        data_root=data_root,
        now=NOW,
    )
    assert next_res.status == "completed"
    final_methods = methods_path.read_text(encoding="utf-8")
    assert "User-edited release check kept verbatim." in final_methods
    assert "Verify artifact checksums after packaging." in final_methods


def test_reconcile_diverged_subpage_write_does_not_overwrite_or_consume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interrupted multi-subpage write with failed rollback clears cleanly on reconcile."""
    import agentnave.specialist_dream as sd

    data_root, _, bots = _make_v3_env(tmp_path, ("reviewer",))
    bot = bots["reviewer"]
    home = bot.local_dir()
    methods_dir = home / "methods"
    methods_dir.mkdir(parents=True, exist_ok=True)
    (methods_dir / "a.md").write_text("---\ndescription: A\n---\n- Existing method\n", "utf-8")
    (methods_dir / "b.md").write_text("---\ndescription: B\n---\n- Old rule\n", "utf-8")
    (home / "methods.md").write_text(
        "# 方法\n\n## 专题子页\n- `methods/a.md` — A\n- `methods/b.md` — B\n",
        encoding="utf-8",
    )
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-22222222", "task:t-2", "Retract both old items")],
    )
    prep = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prep is not None
    m_a = next(m for m in prep.snapshot.known_methods if m.page == "methods/a.md")
    m_b = next(m for m in prep.snapshot.known_methods if m.page == "methods/b.md")
    orig_write = sd.write_file
    calls = 0

    def fail_second_and_rollback(path: Path, data: bytes) -> None:
        nonlocal calls
        if path.parent != methods_dir:
            orig_write(path, data)
            return
        calls += 1
        if calls == 1:
            orig_write(path, data)
            return
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(sd, "write_file", fail_second_and_rollback)
        with pytest.raises(OSError, match="disk full"):
            finish_specialist_dream(
                bot,
                prep,
                _envelope(
                    prep,
                    proposals=[
                        {
                            "action": "retract",
                            "target": m_a.ref,
                            "old_text": "Existing method",
                            "sources": [f"{scope}/f-22222222"],
                            "reason": "撤回A",
                        },
                        {
                            "action": "retract",
                            "target": m_b.ref,
                            "old_text": "Old rule",
                            "sources": [f"{scope}/f-22222222"],
                            "reason": "撤回B",
                        },
                    ],
                ),
                data_root=data_root,
                now=NOW,
            )

    a_after_crash = (methods_dir / "a.md").read_text(encoding="utf-8")
    b_after_crash = (methods_dir / "b.md").read_text(encoding="utf-8")

    first = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    second = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    assert first is not None and first.status == "conflict"
    assert "partial_write_diverged" in first.summary
    assert second is None
    # Neither subpage was overwritten during reconciliation.
    assert (methods_dir / "a.md").read_text(encoding="utf-8") == a_after_crash
    assert (methods_dir / "b.md").read_text(encoding="utf-8") == b_after_crash
    # Observation remains unconsumed so a later run can re-evaluate against current files.
    assert prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root) is not None


def test_reconcile_diverged_partial_write_keeps_still_present_lines_accurate(
    tmp_path: Path,
) -> None:
    """When two lines were promoted and only one was edited externally, audit reflects both."""
    data_root, _, bots = _make_v3_env(tmp_path, ("reviewer",))
    bot = bots["reviewer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-aaaa1111", "task:t-1", "Check builds and locks.")],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    def _crash(stage: str) -> None:
        if stage == "after_methods_write":
            raise RuntimeError("crash before history")

    payload = _envelope(
        prepared,
        [
            {
                "action": "promote",
                "text": "Keep line A intact in methods.",
                "sources": [f"{scope}/f-aaaa1111"],
                "reason": "Rule A",
            },
            {
                "action": "promote",
                "text": "Line B will be edited by user.",
                "sources": [f"{scope}/f-aaaa1111"],
                "reason": "Rule B",
            },
        ],
    )
    with pytest.raises(RuntimeError, match="crash before history"):
        finish_specialist_dream(
            bot, prepared, payload, data_root=data_root, now=NOW, _fault_hook=_crash
        )

    methods_path = bot.local_dir() / "methods.md"
    edited = methods_path.read_text(encoding="utf-8").replace(
        "Line B will be edited by user.",
        "User replaced line B with custom wording.",
    )
    methods_path.write_text(edited, encoding="utf-8")

    res = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    assert res is not None and res.status == "conflict" and res.run_id is not None
    record = json.loads(
        (data_root / "dreams" / "runs" / f"{res.run_id}.json").read_text(encoding="utf-8")
    )
    assert len(record["applied"]) == 1
    assert "Keep line A intact in methods." in record["applied"][0]["new_text"]
    assert len(record["unapplied"]) == 1
    assert "Line B will be edited by user." in record["unapplied"][0]["new_text"]
    assert record["unapplied"][0]["reject_reason"] == "partial_write_diverged"
    # History records only the line that actually remained on disk.
    history = _read_history(data_root, bot.id)
    assert len(history) == 1
    added_raw = history[0]["added"]
    assert isinstance(added_raw, list)
    added_text = json.dumps(added_raw, ensure_ascii=False)
    assert "Keep line A intact in methods." in added_text
    assert "Line B" not in added_text
    assert reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW) is None


def test_reconcile_after_completed_record_written_does_not_overwrite_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Crash after writing the completed run record but before _save_state keeps the record."""
    import agentnave.specialist_dream as sd

    data_root, _, bots = _make_v3_env(tmp_path, ("reviewer",))
    bot = bots["reviewer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-aaaa1111", "task:t-1", "Complete run before state save.")],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    orig_save = sd._save_state  # pyright: ignore[reportPrivateUsage]
    saves = 0

    def fail_final_state_save(root: Path, bot_id: str, state: dict[str, object]) -> None:
        nonlocal saves
        saves += 1
        # Save 1 writes pending_commits; save 2 clears pending_commits after writing run record.
        if saves == 2:
            raise RuntimeError("crash before final state save")
        orig_save(root, bot_id, state)

    payload = _envelope(
        prepared,
        [
            {
                "action": "promote",
                "text": "Completed run method line.",
                "sources": [f"{scope}/f-aaaa1111"],
                "reason": "Completed check",
            }
        ],
    )
    with monkeypatch.context() as patch:
        patch.setattr(sd, "_save_state", fail_final_state_save)
        with pytest.raises(RuntimeError, match="crash before final state save"):
            finish_specialist_dream(bot, prepared, payload, data_root=data_root, now=NOW)

    # User edits the landed line before reconciliation runs.
    methods_path = bot.local_dir() / "methods.md"
    user_text = methods_path.read_text(encoding="utf-8").replace(
        "Completed run method line.", "User refined completed line."
    )
    methods_path.write_text(user_text, encoding="utf-8")

    res = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    assert res is not None and res.status == "completed" and res.run_id is not None
    record = json.loads(
        (data_root / "dreams" / "runs" / f"{res.run_id}.json").read_text(encoding="utf-8")
    )
    assert record["status"] == "completed"
    assert len(record["applied"]) == 1
    assert methods_path.read_text(encoding="utf-8") == user_text
    assert reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW) is None


def test_reconcile_diverged_after_history_write_does_not_duplicate_history(
    tmp_path: Path,
) -> None:
    """F2: crash after history write + external edit of one line must not duplicate history."""
    data_root, _, bots = _make_v3_env(tmp_path, ("reviewer",))
    bot = bots["reviewer"]
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-aaaa1111", "task:t-1", "Promote two rules.")],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None

    def _crash(stage: str) -> None:
        if stage == "after_history_write":
            raise RuntimeError("crash after history write")

    payload = _envelope(
        prepared,
        [
            {
                "action": "promote",
                "text": "History rule A stays intact.",
                "sources": [f"{scope}/f-aaaa1111"],
                "reason": "Rule A",
            },
            {
                "action": "promote",
                "text": "History rule B gets edited.",
                "sources": [f"{scope}/f-aaaa1111"],
                "reason": "Rule B",
            },
        ],
    )
    with pytest.raises(RuntimeError, match="crash after history write"):
        finish_specialist_dream(
            bot, prepared, payload, data_root=data_root, now=NOW, _fault_hook=_crash
        )

    assert len(_read_history(data_root, bot.id)) == 1
    methods_path = bot.local_dir() / "methods.md"
    methods_path.write_text(
        methods_path.read_text(encoding="utf-8").replace(
            "History rule B gets edited.", "User edited rule B."
        ),
        encoding="utf-8",
    )

    res = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    assert res is not None and res.status == "conflict"
    # Existing full history entry already covers rule A; reconciliation must not append a duplicate.
    assert len(_read_history(data_root, bot.id)) == 1
    assert reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW) is None


def test_reconcile_diverged_with_intact_split_records_parent_and_subpage_history(
    tmp_path: Path,
) -> None:
    """F1: intact split + diverged promote records history for both methods.md and the subpage."""
    data_root, _, bots = _make_v3_env(tmp_path, ("reviewer",))
    bot = bots["reviewer"]
    home = bot.local_dir()
    # Seed methods.md over the split threshold (4096 bytes) so split is allowed.
    filler = "\n".join(f"- Existing padding rule {i:03d}: " + ("x" * 60) for i in range(65))
    (home / "methods.md").write_text(
        f"# 方法\n\n- Moveable split rule one.\n{filler}\n", encoding="utf-8"
    )
    scope = _seed_project(
        bot,
        "/repos/alpha/.git",
        "/repos/alpha",
        [("2026-12-13", "f-aaaa1111", "task:t-1", "Split oversized methods and promote one rule.")],
    )
    prepared = prepare_specialist_dream(bot, scope, day=DAY, data_root=data_root)
    assert prepared is not None
    moveable = next(
        m for m in prepared.snapshot.known_methods if "Moveable split rule one." in m.raw_line
    )

    def _crash(stage: str) -> None:
        if stage == "after_methods_write":
            raise RuntimeError("crash before history")

    payload = _envelope(
        prepared,
        [
            {
                "action": "split",
                "subpage": "methods/perf.md",
                "description": "性能相关方法",
                "targets": [{"target": moveable.ref, "old_text": moveable.raw_line}],
                "reason": "拆出性能子页",
            },
            {
                "action": "promote",
                "text": "Promoted rule that user edits.",
                "sources": [f"{scope}/f-aaaa1111"],
                "reason": "新增规则",
            },
        ],
    )
    with pytest.raises(RuntimeError, match="crash before history"):
        finish_specialist_dream(
            bot, prepared, payload, data_root=data_root, now=NOW, _fault_hook=_crash
        )

    methods_path = home / "methods.md"
    methods_path.write_text(
        methods_path.read_text(encoding="utf-8").replace(
            "Promoted rule that user edits.", "User changed promoted rule."
        ),
        encoding="utf-8",
    )

    res = reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW)
    assert res is not None and res.status == "conflict" and res.run_id is not None
    record = json.loads(
        (data_root / "dreams" / "runs" / f"{res.run_id}.json").read_text(encoding="utf-8")
    )
    assert [item["action"] for item in record["applied"]] == ["split"]
    assert [item["action"] for item in record["unapplied"]] == ["promote"]
    history = _read_history(data_root, bot.id)
    by_file = {str(item["file"]): item for item in history}
    assert f"bots/{bot.id}/methods.md" in by_file
    assert f"bots/{bot.id}/methods/perf.md" in by_file
    assert "Moveable split rule one." in json.dumps(
        by_file[f"bots/{bot.id}/methods.md"]["removed"], ensure_ascii=False
    )
    assert "methods/perf.md" in json.dumps(
        by_file[f"bots/{bot.id}/methods.md"]["added"], ensure_ascii=False
    )
    assert "Moveable split rule one." in json.dumps(
        by_file[f"bots/{bot.id}/methods/perf.md"]["added"], ensure_ascii=False
    )
    assert reconcile_specialist_dream(bot, scope, data_root=data_root, now=NOW) is None
