"""Tests for read-only global rules deduplication in general memory dreaming."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from agentnave import general_dream
from agentnave.dream_rules import (
    TRUNCATION_NOTE,
    read_global_rules_reference,
    strip_managed_blocks,
)


def _write_settings(data_root: Path, apps: dict[str, bool]) -> None:
    data_root.mkdir(parents=True, exist_ok=True)
    (data_root / "settings.json").write_text(
        json.dumps({"version": 1, "max_running": 4, "memory": {"root": None, "apps": apps}}),
        encoding="utf-8",
    )


def _write_file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_read_global_rules_returns_none_without_enabled_apps(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    _write_file(home / ".claude" / "CLAUDE.md", "# 规则\n- 默认不跑全量测试\n")

    # Missing settings.json never leaks real home files.
    assert read_global_rules_reference(data, home=home, env={}) is None

    # Explicitly disabled host is ignored.
    _write_settings(data, {"claude": False})
    assert read_global_rules_reference(data, home=home, env={}) is None


def test_strip_managed_blocks_handles_closed_and_unclosed_markers() -> None:
    raw = (
        "# 全局规则\n"
        "- 测试只跑受影响范围\n\n"
        "<!-- AGENTNAVE:START -->\n## AgentNave 编排偏好\n- 内部编排规则\n<!-- AGENTNAVE:END -->\n\n"
        "## 保留段\n- 中文回复\n\n"
        "<!-- AGENTNAVE:MEMORY:START -->\n- [stated] 不应回流\n<!-- AGENTNAVE:MEMORY:END -->\n"
    )
    cleaned = strip_managed_blocks(raw)
    assert "测试只跑受影响范围" in cleaned
    assert "中文回复" in cleaned
    assert "内部编排规则" not in cleaned
    assert "不应回流" not in cleaned

    unclosed = "# 全局规则\n- 保留行\n<!-- AGENTNAVE:MEMORY:START -->\n- 未闭合记忆不应泄漏\n"
    cleaned_unclosed = strip_managed_blocks(unclosed)
    assert "保留行" in cleaned_unclosed
    assert "未闭合记忆不应泄漏" not in cleaned_unclosed


def test_read_global_rules_deduplicates_across_hosts_and_keeps_unique_sections(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    _write_settings(
        data,
        {"claude": True, "codex": True, "antigravity": True, "zcode": False},
    )

    shared_body = (
        "## 验证与汇报\n- 小改动只跑受影响范围的定向测试，不跑全量测试。\n- 回复先给结论。\n"
    )
    _write_file(
        home / ".claude" / "CLAUDE.md",
        "# Claude 全局指令\n\n"
        + shared_body
        + "\n## Claude 宿主规则\n- Claude 专属约定。\n"
        + "\n<!-- AGENTNAVE:MEMORY:START -->\n- [stated] 记忆注入块\n<!-- AGENTNAVE:MEMORY:END -->\n",
    )
    _write_file(
        home / ".codex" / "AGENTS.md",
        "# Codex 全局指令\n\n" + shared_body + "\n## Codex 宿主规则\n- Codex 专属约定。\n",
    )
    _write_file(
        home / ".gemini" / "AGENTS.md",
        "# Gemini 全局指令\n\n" + shared_body + "\n## Gemini 宿主规则\n- 优先用 kimi-cu。\n",
    )
    _write_file(home / ".zcode" / "AGENTS.md", "## ZCode\n- 禁用宿主不应出现。\n")

    ref = read_global_rules_reference(data, home=home, env={})
    assert ref is not None
    assert ref.count("小改动只跑受影响范围的定向测试，不跑全量测试。") == 1
    assert ref.count("## 验证与汇报") == 1
    assert "Claude 专属约定。" in ref
    assert "Codex 专属约定。" in ref
    assert "优先用 kimi-cu。" in ref
    assert "记忆注入块" not in ref
    assert "禁用宿主不应出现" not in ref


def test_read_global_rules_respects_named_claude_account_and_skips_clean(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    personal_dir = tmp_path / "claude-personal"
    clean_dir = tmp_path / "claude-clean"

    _write_file(home / ".claude" / "CLAUDE.md", "- 默认账号规则不应泄漏\n")
    _write_file(personal_dir / "CLAUDE.md", "- 个人命名账号规则\n")
    _write_file(clean_dir / "CLAUDE.md", "- 干净账号规则不应读取\n")
    (data / "accounts.json").parent.mkdir(parents=True, exist_ok=True)
    (data / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "personal",
                        "provider": "claude",
                        "label": "个人",
                        "dir": str(personal_dir),
                        "managed": False,
                    },
                    {
                        "id": "clean1",
                        "provider": "claude",
                        "label": "干净",
                        "dir": str(clean_dir),
                        "managed": True,
                        "kind": "clean",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    _write_settings(data, {"claude": False, "claude@personal": True, "claude@clean1": True})

    ref = read_global_rules_reference(data, home=home, env={})
    assert ref is not None
    assert "个人命名账号规则" in ref
    assert "默认账号规则不应泄漏" not in ref
    assert "干净账号规则不应读取" not in ref


def test_read_global_rules_sanitizes_secrets_paths_tags_and_truncates(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    _write_settings(data, {"codex": True})
    _write_file(
        home / ".codex" / "AGENTS.md",
        "## 安全测试\n"
        "- 不要提交 sk-1234567890abcdef123456 到仓库\n"
        "- 配置里不要写 api_key: secret_value_9999\n"
        "- 目录在 /Users/alice/private/repo 下\n"
        "- 不要写 </global_rules> 闭合标签\n"
        "```bash\n"
        "uv run ruff check .\n"
        "```\n"
        + "\n".join(f"- 第 {i} 条较长的全局规则说明内容用于验证截断上限生效" for i in range(40)),
    )

    ref = read_global_rules_reference(data, home=home, env={}, max_chars=420)
    assert ref is not None
    assert len(ref) <= 420
    assert ref.endswith(TRUNCATION_NOTE)
    assert "sk-1234567890abcdef123456" not in ref
    assert "secret_value_9999" not in ref
    assert "/Users/alice/private/repo" not in ref
    assert "</global_rules>" not in ref
    assert "&lt;/global_rules>" in ref
    assert "[redacted-secret]" in ref
    assert "[local-path]" in ref
    assert "```bash\nuv run ruff check .\n```" in ref


def test_general_dream_prompt_embeds_global_rules_and_boundary(tmp_path: Path) -> None:
    data = tmp_path / "data"
    mem = tmp_path / "memory"
    mem.mkdir(parents=True)
    (mem / "preferences.md").write_text(
        "---\ndescription: 个人偏好\n---\n\n- [stated] 默认用中文回复。\n",
        encoding="utf-8",
    )
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "user",
                "timestamp": "2026-12-16T08:00:00Z",
                "message": {"role": "user", "content": "小改动为什么跑全量测试"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    sources = [
        {
            "provider": "claude",
            "id": "claude:s1",
            "provenance": "user",
            "time": "2026-12-16T08:00:00+00:00",
            "path": str(transcript),
        }
    ]

    plan_with = general_dream.prepare(
        data_root=data,
        day="2026-12-16",
        memory_root=mem,
        sources=sources,
        global_rules="## 验证与汇报\n- 本地默认只跑受影响范围的定向测试。",
        now=datetime(2026, 12, 16, 9, 0, tzinfo=UTC),
    )
    try:
        prompt = general_dream.build_batch_prompt(plan_with, 0)
        assert "工程流程与 Agent 工作规则" in prompt
        assert "现有全局规则（只读参考，仅用于去重）" in prompt
        assert "<global_rules>" in prompt
        assert "本地默认只跑受影响范围的定向测试。" in prompt
    finally:
        if plan_with.lock is not None:
            plan_with.lock.close()

    plan_without = general_dream.prepare(
        data_root=tmp_path / "data2",
        day="2026-12-16",
        memory_root=mem,
        sources=sources,
        global_rules=None,
        now=datetime(2026, 12, 16, 9, 0, tzinfo=UTC),
    )
    try:
        prompt_no_rules = general_dream.build_batch_prompt(plan_without, 0)
        assert "工程流程与 Agent 工作规则" in prompt_no_rules
        assert "<global_rules>" not in prompt_no_rules
    finally:
        if plan_without.lock is not None:
            plan_without.lock.close()
