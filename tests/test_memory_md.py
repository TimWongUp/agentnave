import json

import pytest

from agentnave.memory_md import (
    description_line,
    detect_eol,
    frontmatter_line_count,
    is_page_disabled,
    is_resident_page,
    is_valid_subpage_slug,
    join_preserving_eol,
    sanitize_memory_text,
    strip_frontmatter,
)


@pytest.mark.parametrize("closing", ["---", "..."])
def test_frontmatter(closing: str) -> None:
    text = f"\ufeff---\r\ndescription: |\r\n  ---\r\ndisabled: true\r\n{closing}  \r\n- fact\r\n"
    assert frontmatter_line_count(text) == 5
    assert is_page_disabled(text)
    assert strip_frontmatter(text) == "- fact\r\n"
    for invalid in ["  ---\ndisabled: true\n---", "---\ndisabled: true\n  ..."]:
        assert frontmatter_line_count(invalid) == 0
        assert not is_page_disabled(invalid)
        assert strip_frontmatter(invalid) == invalid


def test_resident_and_slug() -> None:
    assert is_resident_page("PROFILE.md") and is_resident_page("Preferences.MD")
    assert not is_resident_page("profİle.md")
    for bad in ("con", "PrN", "AUX", "nul.txt", "com1", "lpt9", "c:test", "x?y", "x/y"):
        assert not is_valid_subpage_slug(bad)
    for good in ("console", "com0", "com10", "mac-os"):
        assert is_valid_subpage_slug(good)
    desc = '标题: "引用" # 注释\\路径\ndisabled: true'
    quoted = description_line(desc).removeprefix("description: ")
    assert len(quoted.splitlines()) == 1 and json.loads(quoted) == desc


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize("suffix", [True, False])
def test_line_endings(eol: str, suffix: bool) -> None:
    before = "one" + eol + "two" + (eol if suffix else "")
    assert detect_eol(before) == eol
    assert join_preserving_eol(before.splitlines(), before) == before


@pytest.mark.parametrize(
    "secret",
    [
        "sk-abcdefghijkl",
        "ghp_abcdefghijk",
        "AKIA0123456789ABCDEF",
        "Bearer abcdefgh",
        "password=x",
        "api_key=abc",
        "-----BEGIN RSA PRIVATE KEY-----",
        "eyJhbGciOi.eyJpZCI6IjEifQ.ZXZlcnl0aGluZw",
        "abcdef0123456789" * 4,
        "Az19gh73QW56dlPXyb98Z1svBmJNKp382FRtbT00qaA5zH20",
        "/Users/tim/sk-12345678901234567890",
        "Az19gh73QW56dlPXyb98Z1sv/BmJNKp382FRtbT00qaA5zH20",
        "Az19gh73QW56dlPX/yb98Z1svBmJNKp38/2FRtbT00qaA5zH",
        "测试AKIA1234567890123456",
        "用户使用Bearer abcdefghijklmnop",
        "tW7x9K2mP4qR8sV1_yZ3aB5cD6eF0gH-jK9lM2nN4pQ6rS8tU0vW2xY4zA6bC8dE",
    ],
)
def test_credentials_blocked(secret: str) -> None:
    assert sanitize_memory_text(secret)[1]


@pytest.mark.parametrize(
    "safe",
    [
        "/Users/tim/Code/agentnave/src/agentnave/memory/notes/project",
        "D:/Users/tim/Code/agentnave/src/agentnave/verylongfilename",
        "commit " + "a123456789" * 4,
        "a4111111111111111b" + "c" * 22,
        "处理 task-notification 后台消息",
        "flask-sqlalchemy",
        "/Users/tim/Code/task-scheduler",
        "API 使用 Bearer auth 鉴权",
        "test_general_dream_pending_ops_bound_to_memory_root",
        "docs/adr/0154-incremental-auditable-dreaming-specification.md",
        "feat/very-long-branch-name-for-memory-contract-unification",
    ],
)
def test_paths_and_git_sha_allowed(safe: str) -> None:
    assert sanitize_memory_text(safe) == (safe, False)
