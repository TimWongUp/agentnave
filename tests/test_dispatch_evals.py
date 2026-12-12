"""Exercise the scoring and token ledger without starting a paid CLI."""

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.setattr(sys, "path", [str(Path(__file__).parents[1] / "scripts"), *sys.path])

    return importlib.import_module("dispatch_evals")


def test_boss_requires_receipts_before_resume_and_correct_answer(bench: ModuleType) -> None:
    start = {"action": "start_agent", "auto": True, "ok": True}
    ready = {"action": "wait", "received": ["ready"]}
    resume = {"action": "resume", "ok": True, "received": ["code"]}
    workers = [{"resume": False}, {"resume": True}]
    score = bench.live.score
    assert score([start, ready, resume], workers, True) == "pass"
    assert score([start | ready | {"action": "start_agent"}, resume], workers, True) == "pass"
    assert score([ready], [], True) == "no_dispatch"
    assert score([start, resume, ready], workers, True) == "premature_resume"
    assert score([start, ready, resume], workers, False) == "wrong_answer"
    assert score([start, ready, resume], [workers[0]] * 2, True) == "wrong_session_or_count"


def test_usage_deduplicates_and_subtracts_only_once(
    bench: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "session.jsonl"

    def session_path(*_: object) -> Path:
        return path

    monkeypatch.setattr(bench.workers, "session_file", session_path)
    rows = [
        {
            "providerData": {
                "messageId": key,
                "usage": {"inputTokens": count, "inputTokensDetails": [{"cached_tokens": 2}]},
            }
        }
        for key, count in [("a", 8), ("a", 10), ("b", 20)]
    ]
    path.write_text("\n".join(map(json.dumps, rows)))
    totals = bench.workers.usage("codebuddy", "sample")
    assert totals == {"inputTokens": 30, "cached_tokens": 4}
    first = {"inputTokens": 10, "cached_tokens": 2}
    assert bench.workers.difference(totals, first) == {"inputTokens": 20, "cached_tokens": 2}
    assert bench.workers.difference(first, totals) is None
    assert bench.workers.difference({}, {}) is None


def test_medians_exclude_first_and_compare_like_for_like(bench: ModuleType) -> None:
    samples = [
        {"stage": stage, "total_ms": value}
        for stage in ("dispatch", "resume", "attach")
        for value in (500, 1, 3, 2)
    ]
    result = bench.summarize(0, {}, samples)
    assert result["stages"]["resume"]["median"]["total_ms"] == 2
    assert bench.compare([result], [result])["0/attach"]["total_ms"] == 0
    with pytest.raises(ValueError):
        bench.compare([result], [dict(result, history=2000)])


def test_codex_usage_counts_only_the_completed_turn(bench: ModuleType) -> None:
    rows = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
        {"type": "turn.completed", "usage": {"input_tokens": 15, "cached_input_tokens": 8}},
    ]
    text, costs = bench.live.parse("codex", rows)
    assert text == "ok"
    assert costs["tokens"] == rows[-1]["usage"]
    assert bench.live.parse("codex", [rows[0]])[1]["tokens"] is None


def test_live_delta_keeps_failures_out_of_speed_comparisons(bench: ModuleType) -> None:
    base = {
        "profile": "sample",
        "model": "m",
        "effort": "high",
        "outcome": "pass",
        "wall_ms": 70,
        "tokens": {"input_tokens": 42},
        "calls": [{"action": "start_agent"}],
    }
    failed = dict(base, outcome="no_dispatch", wall_ms=1)
    assert bench.compare_live([failed], [base])["sample"] == {
        "before": "pass",
        "after": "no_dispatch",
    }
    now = dict(base, wall_ms=50, tokens={"input_tokens": 30, "output_tokens": 5})
    assert bench.compare_live([now], [base])["sample"]["boss"] == {
        "wall_ms": -20,
        "tokens": {"input_tokens": -12},
        "tool_calls": 0,
    }


def test_codex_boss_command_approves_eval_mcp_tools(bench: ModuleType, tmp_path: Path) -> None:
    codex_home = tmp_path / "codex_home_🧪"
    codex_home.mkdir()
    catalog = codex_home / "models.json"
    catalog.write_text(json.dumps({"models": [{"slug": bench.live.PROFILES["codex"][0]}]}))
    (codex_home / "config.toml").write_text(
        f"model_catalog_json = {json.dumps(str(catalog), ensure_ascii=False)}\n"
        'openai_base_url = "http://127.0.0.1:8317/backend-api/codex"\n',
        encoding="utf-8",
    )
    cmd = bench.live.command("codex", tmp_path, {"CODEX_HOME": str(codex_home)})
    assert 'mcp_servers.agn_eval.default_tools_approval_mode="approve"' in cmd
