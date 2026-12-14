"""General-memory dreaming: prompt preparation, fake prefilter, journal, limits, retries
(ADR-0152 §5, ADR-0153). No real model or real memory root is touched."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agentnave.decision_model import Answers, DecisionError, YesNoAnswer
from agentnave.general_dream import (
    PAGE_LIMIT_CHARS,
    DreamPlan,
    finish,
    journal_path,
    page_sizes,
    parse_sources,
    prepare,
    size_alerts,
)

DAY = "2026-12-14"
WHEN = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


def _source(id: str = "s1", provenance: str = "user") -> dict[str, object]:
    return {
        "id": id,
        "path": f"/sessions/{id}.jsonl",
        "provider": "claude",
        "provenance": provenance,
        "time": "2026-12-14T08:00:00Z",
        "locator": "lines 10-40",
    }


@pytest.fixture
def memory(tmp_path: Path) -> Path:
    root = tmp_path / "memory"
    (root / "life").mkdir(parents=True)
    (root / "profile.md").write_text(
        "---\ndescription: 身份\n---\n- [stated] Tim 是工程师 [2026-11-28]\n", encoding="utf-8"
    )
    (root / "preferences.md").write_text(
        "---\ndescription: 偏好\n---\n- [stated] Tim 喜欢短回复 [2026-11-28]\n", encoding="utf-8"
    )
    (root / "work.md").write_text(
        "---\ndescription: 工作\n---\n- [observed] 在做 AgentNave [2026-12-01]\n", encoding="utf-8"
    )
    (root / "life.md").write_text("---\ndescription: 生活\n---\n子页见 life/\n", encoding="utf-8")
    (root / "life" / "住处.md").write_text("- [observed] 住在杭州 [2026-12-01]\n", encoding="utf-8")
    return root


@pytest.fixture
def data(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    root.mkdir()
    return root


def _plan(data: Path, memory: Path, sources: list[dict[str, object]], **kwargs: Any) -> DreamPlan:
    return prepare(data_root=data, day=DAY, memory_root=memory, sources=sources, **kwargs)


def test_prompt_is_one_shot_authorized_and_protects_stated(data: Path, memory: Path) -> None:
    plan = _plan(data, memory, [_source()])
    assert plan.state == "ready"
    prompt = plan.prompt
    assert "单独授权的通用记忆任务，不是用户对话" in prompt
    assert "只有能引用用户原话时才修改或撤销" in prompt
    assert 'provenance="unknown" 的消息都不算用户表态' in prompt
    assert "不新建、改名或删除页和子页" in prompt
    assert f"记忆根是 {memory}" in prompt
    assert "id=s1 provider=claude provenance=user" in prompt
    assert "locator=lines 10-40" in prompt
    assert "- preferences.md（" in prompt and "偏好" in prompt
    assert "子页 life/住处.md" in prompt
    assert "不安排后续任务" in prompt
    assert "1 个来源（用户原话 1 个）" in plan.summary


def test_skill_text_is_embedded_and_capped(data: Path, memory: Path) -> None:
    plan = _plan(data, memory, [_source()], skill="先看目录，再逐页整理。")
    assert "<dream_skill>\n先看目录，再逐页整理。\n</dream_skill>" in plan.prompt
    with pytest.raises(ValueError):
        _plan(data, memory, [_source()], skill="x" * 64_001)


def test_no_sources_runs_nothing(data: Path, memory: Path) -> None:
    plan = _plan(data, memory, [])
    assert plan.state == "no_new_sources"
    assert plan.prompt == ""
    result = finish(plan, now=WHEN)
    assert result.status == "skipped"
    assert not (data / "dreams").exists()


def test_sources_are_validated_strictly() -> None:
    with pytest.raises(ValueError, match="未知"):
        parse_sources([{**_source(), "extra": 1}])
    with pytest.raises(ValueError, match="provenance"):
        parse_sources([{**_source(), "provenance": "boss"}])
    with pytest.raises(ValueError, match="重复"):
        parse_sources([_source(), _source()])
    with pytest.raises(ValueError, match="非空字符串"):
        parse_sources([{**_source(), "id": ""}])
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        prepare(data_root=Path("/tmp"), day="14-12-2026", memory_root=Path("/tmp"), sources=[])
    with pytest.raises(ValueError, match="有效"):
        prepare(data_root=Path("/tmp"), day="2026-02-30", memory_root=Path("/tmp"), sources=[])


def test_oversized_first_level_page_is_split_one_level(data: Path, memory: Path) -> None:
    big = "- [observed] 事项\n" * 700
    (memory / "life.md").write_text(f"---\ndescription: 生活\n---\n{big}", encoding="utf-8")
    (memory / "life" / "健康.md").write_text("x" * 6000, encoding="utf-8")
    plan = _plan(data, memory, [_source()])
    assert "需要拆分的页" in plan.prompt
    assert "life.md 共" in plan.prompt and "只拆一层" in plan.prompt
    assert any("1 个页需要拆分" in plan.summary for _ in [0])
    pages = {page.path: page for page in page_sizes(memory)}
    assert pages["life.md"].chars > PAGE_LIMIT_CHARS
    alerts = size_alerts(page_sizes(memory))
    assert any(alert.startswith("life/健康.md") for alert in alerts)
    assert not any(alert.startswith("life.md 共") for alert in alerts)


def test_l0_pages_only_produce_compress_alerts(data: Path, memory: Path) -> None:
    (memory / "profile.md").write_text("- [stated] x [2026-11-28]\n" * 40, encoding="utf-8")
    (memory / "preferences.md").write_text("- [stated] y [2026-11-28]\n" * 100, encoding="utf-8")
    plan = _plan(data, memory, [_source()])
    assert "常驻页不拆分" in plan.prompt
    assert any(alert.startswith("profile.md") for alert in plan.alerts)
    assert any(alert.startswith("preferences.md") for alert in plan.alerts)
    result = finish(plan, now=WHEN)
    assert result.status == "completed"
    assert any("建议请用户压缩" in alert for alert in result.alerts)


def test_prefilter_drops_only_clear_rejections(data: Path, memory: Path) -> None:
    seen: list[str] = []

    def scorer(text: str) -> Answers:
        seen.append(text)
        if text == "寒暄":
            return {"worth": YesNoAnswer(probability=0.05)}
        if text == "出错":
            return {"worth": DecisionError("network", "request failed")}
        return {"worth": YesNoAnswer(probability=0.9)}

    sources = [_source("a"), _source("b"), _source("c"), _source("d")]
    plan = _plan(
        data,
        memory,
        sources,
        prefilter=True,
        scorer=scorer,
        excerpts={"a": "寒暄", "b": "出错", "c": "用户说喜欢短回复"},
    )
    assert seen == ["寒暄", "出错", "用户说喜欢短回复"]
    assert plan.excluded == ("a",)
    assert [source.id for source in plan.sources] == ["b", "c", "d"]
    assert "id=a " not in plan.prompt
    assert "预过滤去掉 1 个" in plan.summary
    with pytest.raises(ValueError, match="打分器"):
        _plan(data, memory, sources, prefilter=True)


def test_prefilter_emptying_every_source_skips_the_run(data: Path, memory: Path) -> None:
    def reject(_text: str) -> Answers:
        return {"worth": YesNoAnswer(probability=0.0)}

    plan = _plan(data, memory, [_source()], prefilter=True, scorer=reject, excerpts={"s1": "寒暄"})
    assert plan.state == "no_new_sources"
    assert plan.excluded == ("s1",)
    assert not journal_path(data, DAY).exists()


def test_finish_journals_counts_without_copying_text(data: Path, memory: Path) -> None:
    plan = _plan(data, memory, [_source()])
    (memory / "work.md").write_text(
        "---\ndescription: 工作\n---\n"
        "- [observed] 在做 AgentNave [2026-12-01]\n"
        "- [observed] 换了新工位 [2026-12-14]（来源：s1）\n",
        encoding="utf-8",
    )
    result = finish(plan, now=WHEN)
    assert result.status == "completed"
    assert result.changed == ("work.md",)
    journal = journal_path(data, DAY).read_text(encoding="utf-8")
    assert "work.md +1/-0" in journal
    assert "换了新工位" not in journal
    assert "s1(claude)" in journal
    assert result.journal_path == journal_path(data, DAY)


def test_splits_are_reported_as_new_subpages(data: Path, memory: Path) -> None:
    big = "- [observed] 事项\n" * 700
    (memory / "life.md").write_text(f"---\ndescription: 生活\n---\n{big}", encoding="utf-8")
    plan = _plan(data, memory, [_source()])
    (memory / "life" / "健康.md").write_text("- [observed] 早睡\n", encoding="utf-8")
    (memory / "life.md").write_text(
        "---\ndescription: 生活\n---\n- 子页见 life/\n", encoding="utf-8"
    )
    result = finish(plan, now=WHEN)
    assert result.status == "completed"
    journal = journal_path(data, DAY).read_text(encoding="utf-8")
    assert "拆分：life/健康.md" in journal


def test_vanished_stated_line_is_a_conflict_and_not_completed(data: Path, memory: Path) -> None:
    plan = _plan(data, memory, [_source()])
    (memory / "preferences.md").write_text(
        "---\ndescription: 偏好\n---\n- [observed] 回复偏短 [2026-12-14]（来源：s1）\n",
        encoding="utf-8",
    )
    result = finish(plan, now=WHEN)
    assert result.status == "conflict"
    assert result.stated_conflicts == ("preferences.md: Tim 喜欢短回复",)
    journal = journal_path(data, DAY).read_text(encoding="utf-8")
    assert "冲突：[stated] 行不见了：preferences.md" in journal
    assert "Tim 喜欢短回复" not in journal
    again = _plan(data, memory, [_source()])
    assert again.state == "ready"


def test_conflict_is_retried_and_then_journaled_as_completed(data: Path, memory: Path) -> None:
    original = (memory / "preferences.md").read_text(encoding="utf-8")
    plan = _plan(data, memory, [_source()])
    (memory / "preferences.md").write_text(
        "---\ndescription: 偏好\n---\n- [observed] 回复偏短 [2026-12-14]（来源：s1）\n",
        encoding="utf-8",
    )
    assert finish(plan, now=WHEN).status == "conflict"
    (memory / "preferences.md").write_text(original, encoding="utf-8")
    retry = _plan(data, memory, [_source()])
    assert retry.state == "ready"
    assert finish(retry, now=WHEN).status == "completed"
    journal = journal_path(data, DAY).read_text(encoding="utf-8")
    assert journal.count("<!-- dream-digest:") == 2
    assert "· completed" in journal


def test_rewriting_stated_keeps_words_out_of_conflict(data: Path, memory: Path) -> None:
    plan = _plan(data, memory, [_source()])
    (memory / "preferences.md").write_text(
        "---\ndescription: 偏好\n---\n- [stated] Tim 喜欢短回复 [2026-12-14]\n",
        encoding="utf-8",
    )
    result = finish(plan, now=WHEN)
    assert result.status == "completed"
    assert result.stated_conflicts == ()


def test_completed_digest_is_skipped_and_journaled_once(data: Path, memory: Path) -> None:
    first = _plan(data, memory, [_source()])
    assert finish(first, now=WHEN).status == "completed"
    second = _plan(data, memory, [_source()])
    assert second.state == "no_new_sources"
    assert finish(second, now=WHEN).status == "skipped"
    journal = journal_path(data, DAY).read_text(encoding="utf-8")
    assert journal.count("<!-- dream-digest:") == 1
    marker = (data / "dreams" / f"general-{DAY}.json").read_text(encoding="utf-8")
    assert marker.count('"status":"completed"') == 1


def test_lost_marker_does_not_duplicate_the_journal(data: Path, memory: Path) -> None:
    finish(_plan(data, memory, [_source()]), now=WHEN)
    (data / "dreams" / f"general-{DAY}.json").unlink()
    (data / "dreams" / "general-state.json").unlink()
    plan = _plan(data, memory, [_source()])
    assert plan.state == "ready"
    assert finish(plan, now=WHEN).status == "completed"
    assert journal_path(data, DAY).read_text(encoding="utf-8").count("<!-- dream-digest:") == 1


def test_per_session_incremental_skips_unchanged_and_reruns_modified(
    data: Path, memory: Path
) -> None:
    from agentnave.general_dream import unprocessed_sources

    s_a1 = _source("claude:a@11111111")
    s_b1 = _source("claude:b@22222222")
    p1 = _plan(data, memory, [s_a1])
    assert [s.id for s in p1.sources] == ["claude:a@11111111"]
    assert finish(p1, now=WHEN).status == "completed"

    # Unchanged session A is skipped; only new session B is passed to the model.
    assert [s.id for s in unprocessed_sources(data, DAY, [s_a1, s_b1])] == ["claude:b@22222222"]
    p2 = _plan(data, memory, [s_a1, s_b1])
    assert p2.state == "ready"
    assert [s.id for s in p2.sources] == ["claude:b@22222222"]
    assert "claude:a@11111111" not in p2.prompt
    assert "claude:b@22222222" in p2.prompt
    # Failed run does NOT mark session B as processed.
    assert finish(p2, outcome="failed", now=WHEN).status == "failed"

    p3 = _plan(data, memory, [s_a1, s_b1])
    assert p3.state == "ready"
    assert [s.id for s in p3.sources] == ["claude:b@22222222"]
    assert finish(p3, now=WHEN).status == "completed"

    # Both unchanged -> no_new_sources (zero model calls).
    assert unprocessed_sources(data, DAY, [s_a1, s_b1]) == ()
    assert _plan(data, memory, [s_a1, s_b1]).state == "no_new_sources"

    # New turn of session A (newer user timestamp) is processed incrementally without resending B.
    s_a2 = {**_source("claude:a@33333333"), "time": f"{DAY}T15:00:00Z"}
    p4 = _plan(data, memory, [s_a2, s_b1])
    assert p4.state == "ready"
    assert [s.id for s in p4.sources] == ["claude:a@33333333"]
    assert finish(p4, now=WHEN).status == "completed"


def test_legacy_batch_marker_compatibility_without_state_file(data: Path, memory: Path) -> None:
    s1 = _source("claude:legacy@aaaaaaaa")
    finish(_plan(data, memory, [s1]), now=WHEN)
    # Simulate upgrading from an older version that only had general-<day>.json.
    (data / "dreams" / "general-state.json").unlink()
    assert _plan(data, memory, [s1]).state == "no_new_sources"


def test_state_compat_with_old_file_size_revision_and_mtime_fallback(
    data: Path, memory: Path
) -> None:
    # Existing general-state.json entry from pre-fix build (old st_size-hashed suffix).
    old = _source("codex:sess-1@d95b38a5")
    finish(_plan(data, memory, [old]), now=WHEN)

    # Same user timestamp with new revision hash (without st_size) -> still treated as processed.
    same_turn = {**_source("codex:sess-1@a1b2c3d4")}
    assert _plan(data, memory, [same_turn]).state == "no_new_sources"

    # New user timestamp -> must run!
    next_turn = {**_source("codex:sess-1@e5f60718"), "time": f"{DAY}T12:00:00+08:00"}
    assert _plan(data, memory, [next_turn]).state == "ready"

    # mtime-fallback source changing revision within the same timestamp is NOT ignored.
    mtime_old = {
        **_source("grok:g1@11111111"),
        "locator": '{"time_source":"mtime"}',
    }
    finish(_plan(data, memory, [mtime_old]), now=WHEN)
    mtime_grown = {
        **_source("grok:g1@22222222"),
        "locator": '{"time_source":"mtime"}',
    }
    assert _plan(data, memory, [mtime_grown]).state == "ready"


def test_failed_run_records_failure_and_reruns(data: Path, memory: Path) -> None:
    plan = _plan(data, memory, [_source()])
    result = finish(plan, outcome="failed", now=WHEN)
    assert result.status == "failed"
    assert not journal_path(data, DAY).exists()
    assert _plan(data, memory, [_source()]).state == "ready"


def test_second_prepare_conflicts_while_a_run_is_open(data: Path, memory: Path) -> None:
    first = _plan(data, memory, [_source()])
    blocked = _plan(data, memory, [_source("s2", "unknown")])
    assert blocked.state == "in_flight"
    assert "冲突" in blocked.summary
    assert finish(first, now=WHEN).status == "completed"
    later = _plan(data, memory, [_source("s2", "unknown")])
    assert later.state == "ready"


def test_finish_releases_the_lock_when_it_raises(
    data: Path, memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(data, memory, [_source()])
    monkeypatch.setenv("AGENTNAVE_PREVIEW", "1")
    with pytest.raises(ValueError, match="预览版"):
        finish(plan, now=WHEN)
    monkeypatch.delenv("AGENTNAVE_PREVIEW")
    assert _plan(data, memory, [_source()]).state == "ready"


def test_preview_prepare_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTNAVE_PREVIEW", "1")
    with pytest.raises(ValueError, match="预览版"):
        prepare(
            data_root=tmp_path / "data",
            day=DAY,
            memory_root=tmp_path / "memory",
            sources=[_source()],
        )
    assert not (tmp_path / "data").exists()


def test_broken_marker_refuses_instead_of_reprocessing(data: Path, memory: Path) -> None:
    (data / "dreams").mkdir()
    (data / "dreams" / f"general-{DAY}.json").write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="无法读取"):
        _plan(data, memory, [_source()])


def test_missing_memory_root_is_rejected(data: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="记忆根不存在"):
        prepare(data_root=data, day=DAY, memory_root=tmp_path / "nope", sources=[_source()])


def test_pages_skip_links_and_hidden_directories(data: Path, memory: Path) -> None:
    (memory / ".trash").mkdir()
    (memory / ".trash" / "old.md").write_text("x" * 6000, encoding="utf-8")
    (memory / "escape.md").symlink_to(memory / "work.md")
    pages = page_sizes(memory)
    assert "escape.md" not in {page.path for page in pages}
    assert not any(page.path.startswith(".trash") for page in pages)


def test_undated_stated_and_downgrade_to_observed_are_conflicts(data: Path, memory: Path) -> None:
    (memory / "preferences.md").write_text(
        "---\ndescription: 偏好\n---\n"
        "- [stated] 无日期原话偏好\n"
        "- [stated] Tim 喜欢短回复 [2026-11-28]\n",
        encoding="utf-8",
    )
    plan = _plan(data, memory, [_source()])
    assert "- [observed] 内容（来源：<id>） [YYYY-MM-DD]" in plan.prompt
    # Downgrade dated [stated] to [observed] and delete undated [stated].
    (memory / "preferences.md").write_text(
        "---\ndescription: 偏好\n---\n- [observed] Tim 喜欢短回复 [2026-12-14]\n",
        encoding="utf-8",
    )
    res = finish(plan, now=WHEN)
    assert res.status == "conflict"
    assert "preferences.md: 无日期原话偏好" in res.stated_conflicts
    assert "preferences.md: Tim 喜欢短回复" in res.stated_conflicts


def test_oversized_split_moving_stated_to_subpage_completes(data: Path, memory: Path) -> None:
    big = "- [observed] 事项\n" * 700
    (memory / "life.md").write_text(
        f"---\ndescription: 生活\n---\n- [stated] 重要生活习惯 [2026-11-28]\n{big}",
        encoding="utf-8",
    )
    plan = _plan(data, memory, [_source()])
    (memory / "life" / "习惯.md").write_text(
        "- [stated] 重要生活习惯 [2026-11-28]\n", encoding="utf-8"
    )
    (memory / "life.md").write_text(
        "---\ndescription: 生活\n---\n- 子页见 life/习惯.md\n", encoding="utf-8"
    )
    res = finish(plan, now=WHEN)
    assert res.status == "completed"
    assert res.stated_conflicts == ()
