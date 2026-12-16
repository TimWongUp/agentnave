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


def _one_source(tmp_path: Path) -> list[dict[str, str]]:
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
    return [
        {
            "provider": "claude",
            "id": "claude:s1",
            "provenance": "user",
            "time": "2026-12-16T08:00:00+00:00",
            "path": str(transcript),
        }
    ]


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
    sources = _one_source(tmp_path)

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


def _fence_lines_balanced(text: str) -> bool:
    open_fence: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if open_fence is None:
            if stripped.startswith(("```", "~~~")):
                open_fence = stripped[:3]
        elif stripped and set(stripped) == {open_fence[0]} and len(stripped) >= 3:
            open_fence = None
    return open_fence is None


def test_read_global_rules_redacts_assignments_urls_jwt_and_private_keys(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    _write_settings(data, {"codex": True})
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlX3ZhbHVl"
    _write_file(
        home / ".codex" / "AGENTS.md",
        "## 凭据\n"
        "- KEY=plainkeyvalue01\n"
        "- TOKEN: plaintokenvalue02\n"
        "- export MY_SERVICE_TOKEN=exportedvalue03\n"
        "- OPENAI_API_KEY=assignedvalue04\n"
        "- 镜像 https://bob:hunter2pass05@mirror.example.com/simple\n"
        f"- 调试用 {jwt}\n"
        "```text\n"
        "-----BEGIN OPENSSH PRIVATE KEY-----\n"
        "b3BlbnNzaC1rZXktdjEAAAAAprivatebody06\n"
        "-----END OPENSSH PRIVATE KEY-----\n"
        "```\n"
        "- 保留的普通规则\n"
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEunclosedprivatebody07\n",
    )

    ref = read_global_rules_reference(data, home=home, env={})
    assert ref is not None
    for secret in (
        "plainkeyvalue01",
        "plaintokenvalue02",
        "exportedvalue03",
        "assignedvalue04",
        "hunter2pass05",
        "bob:",
        jwt,
        "privatebody06",
        "privatebody07",
    ):
        assert secret not in ref
    assert "mirror.example.com" in ref
    assert "保留的普通规则" in ref


def test_read_global_rules_separates_claude_cli_and_desktop_rows(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    config_dir = tmp_path / "claude-config"
    _write_file(home / ".claude" / "CLAUDE.md", "- 桌面默认目录规则\n")
    _write_file(config_dir / "CLAUDE.md", "- 命令行配置目录规则\n")
    env = {"CLAUDE_CONFIG_DIR": str(config_dir)}

    _write_settings(data, {"claude": True, "claude-desktop": False})
    cli_ref = read_global_rules_reference(data, home=home, env=env)
    assert cli_ref is not None
    assert "命令行配置目录规则" in cli_ref
    assert "桌面默认目录规则" not in cli_ref

    _write_settings(data, {"claude": False, "claude-desktop": True})
    desktop_ref = read_global_rules_reference(data, home=home, env=env)
    assert desktop_ref is not None
    assert "桌面默认目录规则" in desktop_ref
    assert "命令行配置目录规则" not in desktop_ref


def test_read_global_rules_ignores_variant_rows_when_default_row_is_off(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    _write_file(home / ".gemini" / "GEMINI.md", "- 关掉的 Antigravity 规则\n")
    _write_file(home / ".grok" / "AGENTS.md", "- 关掉的 Grok 规则\n")
    _write_settings(
        data, {"antigravity": False, "antigravity@t3-x": True, "grok@work": True, "pi@x": True}
    )
    assert read_global_rules_reference(data, home=home, env={}) is None


def test_read_global_rules_never_reaches_clean_or_disabled_dirs_indirectly(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    clean_dir = tmp_path / "claude-clean"
    _write_file(clean_dir / "CLAUDE.md", "- 干净账号规则\n")
    _write_file(home / ".codex-off" / "AGENTS.md", "- 关掉的 Codex 目录规则\n")
    _write_file(home / ".codex-linked" / "AGENTS.md", "- 链接指向的关掉目录规则\n")
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "AGENTS.md").symlink_to(home / ".codex-linked" / "AGENTS.md")
    (data / "accounts.json").parent.mkdir(parents=True, exist_ok=True)
    (data / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "clean1",
                        "provider": "claude",
                        "label": "干净",
                        "dir": str(clean_dir),
                        "managed": True,
                        "kind": "clean",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    _write_file(home / ".zcode" / "AGENTS.md", "- 仍可读的规则\n")
    apps = {
        "claude": True,
        "codex": True,
        "codex@.codex-off": False,
        "codex@.codex-linked": False,
        "zcode": True,
    }
    _write_settings(data, apps)

    # The Claude row's variable points at a clean account; CODEX_HOME at a folder switched off.
    env = {"CLAUDE_CONFIG_DIR": str(clean_dir), "CODEX_HOME": str(home / ".codex-off")}
    ref = read_global_rules_reference(data, home=home, env=env)
    assert ref is not None
    assert "仍可读的规则" in ref
    assert "干净账号规则" not in ref
    assert "关掉的 Codex 目录规则" not in ref

    # The default Codex rule file is a symlink into a folder switched off.
    ref_default = read_global_rules_reference(data, home=home, env={})
    assert ref_default is not None
    assert "链接指向的关掉目录规则" not in ref_default


def test_read_global_rules_skips_only_sources_with_bad_paths(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    _write_file(home / ".codex" / "AGENTS.md", "- 正常 Codex 规则\n")
    _write_file(home / ".claude" / "CLAUDE.md", "- 不应借默认目录读到\n")
    _write_settings(
        data,
        {
            "claude": True,
            "codex": True,
            "codex@~agentnave-no-such-user/x": True,
            "codex@bad\u0000name": True,
        },
    )
    env = {"CLAUDE_CONFIG_DIR": "~agentnave-no-such-user/cfg"}

    ref = read_global_rules_reference(data, home=home, env=env)
    assert ref is not None
    assert "正常 Codex 规则" in ref
    assert "不应借默认目录读到" not in ref


def test_strip_managed_blocks_pairs_marker_kinds_case_insensitively() -> None:
    crossed = (
        "保留甲\n<!-- AGENTNAVE:MEMORY:START -->\n记忆一\n<!-- AGENTNAVE:END -->\n"
        "记忆二\n<!-- AGENTNAVE:MEMORY:END -->\n保留乙\n"
    )
    cleaned = strip_managed_blocks(crossed)
    assert "保留甲" in cleaned and "保留乙" in cleaned
    assert "记忆一" not in cleaned and "记忆二" not in cleaned

    lower = "保留\n<!-- agentnave:memory:start -->\n小写记忆\n<!-- AgentNave:Memory:End -->\n"
    assert "小写记忆" not in strip_managed_blocks(lower)

    nested = (
        "<!-- AGENTNAVE:START -->\n外一\n<!-- AGENTNAVE:START -->\n内\n<!-- AGENTNAVE:END -->\n"
        "外二\n<!-- AGENTNAVE:END -->\n保留尾\n"
    )
    cleaned_nested = strip_managed_blocks(nested)
    assert "外一" not in cleaned_nested and "内" not in cleaned_nested
    assert "外二" not in cleaned_nested
    assert "保留尾" in cleaned_nested

    unclosed = "保留\n<!-- AGENTNAVE:START -->\n编排\n<!-- AGENTNAVE:MEMORY:END -->\n尾巴\n"
    cleaned_unclosed = strip_managed_blocks(unclosed)
    assert "保留" in cleaned_unclosed
    assert "编排" not in cleaned_unclosed and "尾巴" not in cleaned_unclosed


def test_read_global_rules_redacts_home_paths_with_spaces(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    _write_settings(data, {"codex": True})
    _write_file(
        home / ".codex" / "AGENTS.md",
        "- 仓库在 /Users/Alice Smith/repo/app 下\n"
        "- Windows 在 C:\\Users\\Bob Jones\\work\\app 下\n"
        "- 记忆在 ~/notes/memory 下\n",
    )
    ref = read_global_rules_reference(data, home=home, env={})
    assert ref is not None
    for name in ("Alice", "Smith", "Bob", "Jones"):
        assert name not in ref
    assert "~/notes/memory" in ref


def test_read_global_rules_keeps_code_fences_closed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    data = tmp_path / "data"
    _write_settings(data, {"codex": True, "zcode": True})
    # An unclosed fence in one file must not swallow the next host's rules.
    _write_file(home / ".codex" / "AGENTS.md", "## 命令\n```bash\nuv run ruff check .\n")
    _write_file(home / ".zcode" / "AGENTS.md", "- 其他宿主规则\n")
    ref = read_global_rules_reference(data, home=home, env={})
    assert ref is not None
    assert _fence_lines_balanced(ref)
    assert ref.endswith("- 其他宿主规则")

    # Truncation inside a long code block still closes it before the note.
    long_block = "## 长代码\n```text\n" + "\n".join(f"line {i} " * 4 for i in range(80)) + "\n```\n"
    _write_file(home / ".codex" / "AGENTS.md", long_block)
    for limit in (120, 300, 600):
        cut = read_global_rules_reference(data, home=home, env={}, max_chars=limit)
        assert cut is not None
        assert len(cut) <= limit
        assert cut.endswith(TRUNCATION_NOTE)
        assert _fence_lines_balanced(cut)

    (tmp_path / "memory").mkdir()
    plan = general_dream.prepare(
        data_root=tmp_path / "dream-data",
        day="2026-12-16",
        memory_root=tmp_path / "memory",
        sources=_one_source(tmp_path),
        global_rules=cut,
        now=datetime(2026, 12, 16, 9, 0, tzinfo=UTC),
    )
    try:
        prompt = general_dream.build_batch_prompt(plan, 0)
        head, _, _ = prompt.partition("</global_rules>")
        assert _fence_lines_balanced(head)
    finally:
        if plan.lock is not None:
            plan.lock.close()
