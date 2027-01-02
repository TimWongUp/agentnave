from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_checks  # noqa: E402

INDEX = """# ADR 索引

## 现行

| 编号 | 标题 | 状态 | 后续修订或补充 |
| --- | --- | --- | --- |
| 0002 | [二](0002-two.md) | 部分修订 | 0003 |
| 0003 | [三](0003-three.md) | 已接受 | — |

## 已取代或撤销

| 编号 | 标题 | 取代或撤销它的 |
| --- | --- | --- |
| 0001 | [一](0001-one.md) | 0002 |
"""

ADRS = {
    "0001-one.md": "# ADR-0001：一\n\n- 状态：已被 ADR-0002 取代\n\n## 背景\n",
    "0002-two.md": (
        "# ADR-0002：二\n\n- 状态：部分修订\n- 取代 [ADR-0001](0001-one.md)。\n"
        "- 某条由 [ADR-0003](0003-three.md) 修订\n\n## 决定\n\n- 修订 [ADR-0003] 不在头部\n"
    ),
    "0003-three.md": (
        "# ADR-0003：三\n\n- 状态：已接受\n- 修订：\n  - [ADR-0002](0002-two.md) 的某条。\n"
        "- 修订：2026-11-03 补记，提到 [ADR-0001](0001-one.md)。\n"
        "- 补充见 [ADR-0001](0001-one.md)。\n\n## 背景\n"
    ),
}


def write_repo(
    root: Path, index: str = INDEX, overrides: dict[str, str | None] | None = None
) -> None:
    adr = root / "docs" / "adr"
    adr.mkdir(parents=True)
    (adr / "README.md").write_text(index, encoding="utf-8")
    for name, text in {**ADRS, **(overrides or {})}.items():
        if text is not None:
            (adr / name).write_text(text, encoding="utf-8")


def run(root: Path, capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = review_checks.main(["--root", str(root), *args])
    return code, capsys.readouterr().out


def test_consistent_index_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_repo(tmp_path)
    assert run(tmp_path, capsys) == (0, "ADR index: ok\n")


def test_file_missing_from_index_and_broken_link_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_repo(
        tmp_path,
        overrides={"0004-four.md": "# ADR-0004\n\n- 状态：已接受\n", "0003-three.md": None},
    )
    code, out = run(tmp_path, capsys)
    assert code == 1
    assert "0004-four.md: missing from docs/adr/README.md" in out
    assert "ADR-0003 links missing 0003-three.md" in out


def test_status_mismatch_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_repo(tmp_path, index=INDEX.replace("| 已接受 |", "| 部分取代 |"))
    code, out = run(tmp_path, capsys)
    assert code == 1
    assert "0003-three.md: status '已接受' but index says '部分取代'" in out


def test_retired_status_must_name_the_retiring_adr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_repo(tmp_path, overrides={"0001-one.md": "# ADR-0001\n\n- 状态：已被 ADR-0003 取代\n"})
    code, out = run(tmp_path, capsys)
    assert code == 1
    assert "0001-one.md: retired by ADR-0003" in out


def test_revised_adr_missing_from_index_row_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # ADR-0003 lists ADR-0002 under a `修订：` header; drop 0003 from 0002's row.
    write_repo(tmp_path, index=INDEX.replace("| 部分修订 | 0003 |", "| 部分修订 | — |"))
    code, out = run(tmp_path, capsys)
    assert code == 1
    assert "0003-three.md: header changes ADR-0002" in out


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def function(name: str, lines: int) -> str:
    return f"def {name}():\n" + "    x = 1\n" * (lines - 1)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    write_repo(tmp_path)
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "config", "user.name", "test")
    src = tmp_path / "src"
    src.mkdir()
    (src / "old.py").write_text(function("legacy", 120), encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def test_new_long_function_is_a_hint(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "src" / "new.py").write_text(function("fresh", 101), encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text(function("long_test", 150), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 0
    assert "hint: src/new.py: function fresh is 101 lines" in out
    assert "long_test" not in out
    assert run(repo, capsys, "--base", "main~1", "--strict-length")[0] == 1


def test_existing_long_function_is_not_reported(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "src" / "old.py").write_text(function("legacy", 130), encoding="utf-8")
    git(repo, "commit", "-qam", "grow")
    code, out = run(repo, capsys, "--base", "main~1", "--strict-length")
    assert (code, "hint:" in out) == (0, False)


def test_file_crossing_limit_is_a_hint(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "src" / "big.rs").write_text("fn x() {}\n" * 1001, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "big")
    _, out = run(repo, capsys, "--base", "main~1")
    assert "hint: src/big.rs: file grows to 1001 lines" in out


def test_renamed_existing_long_function_and_diverged_base_are_not_reported(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "checkout", "-q", "-b", "feature")
    git(repo, "mv", "src/old.py", "src/moved.py")
    git(repo, "commit", "-q", "-m", "rename")
    # Advance main independently so base != merge-base.
    git(repo, "checkout", "-q", "main")
    (repo / "src" / "other.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main-advance")
    git(repo, "checkout", "-q", "feature")
    code, out = run(repo, capsys, "--base", "main", "--strict-length")
    assert (code, "hint:" in out) == (0, False)


def test_new_long_rust_inline_tests_is_reported(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rust_file = repo / "src" / "inline.rs"
    rust_file.write_text(
        "fn ok() {}\n#[cfg(test)]\nmod tests {\n" + "    #[test] fn t() {}\n" * 100 + "}\n",
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "rust-inline-tests")
    code, out = run(repo, capsys, "--base", "main~1", "--strict-length")
    assert code == 1
    assert "inline mod tests is 103 lines" in out


def test_broken_markdown_link_in_root_doc_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_repo(tmp_path)
    (tmp_path / "AGENTS.md").write_text(
        "See [missing](docs/does-not-exist.md).\n", encoding="utf-8"
    )
    code, out = run(tmp_path, capsys)
    assert code == 1
    assert "AGENTS.md: broken link target 'docs/does-not-exist.md'" in out


def test_markdown_link_check_handles_code_spans_titles_and_angle_brackets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_repo(tmp_path)
    (tmp_path / "docs" / "real file.md").write_text("# real\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(
        'See [ok](docs/adr/README.md "ADR Index") and [spaced](<docs/real file.md>).\n'
        "Inline `[fake](docs/missing-inline.md)` and [label]`x`(docs/not-a-link.md) are ignored.\n"
        "~~~markdown\n[fenced](docs/missing-fenced.md)\n~~~~\n",
        encoding="utf-8",
    )
    code, out = run(tmp_path, capsys)
    assert code == 0, out

    (tmp_path / "AGENTS.md").write_text("![broken](docs/missing.png)\n", encoding="utf-8")
    code, out = run(tmp_path, capsys)
    assert code == 1
    assert "docs/missing.png" in out


def test_rust_inline_test_lines_handles_cfg_all_and_trailing_prod_code(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rust_file = repo / "src" / "mixed.rs"
    # Small inline test module + #[cfg(not(test))] prod module must NOT trigger.
    rust_file.write_text(
        "#[cfg(test)]\nmod small {\n    fn a() {}\n}\n"
        "#[cfg(not(test))]\nmod prod_only {\n" + "    fn p() {}\n" * 110 + "}\n",
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "small-test-plus-prod")
    code, out = run(repo, capsys, "--base", "main~1", "--strict-length")
    assert code == 0, out

    # Block comment `/* } */` and raw string `r#"}"#` inside mod tests must not end count early.
    rust_file.write_text(
        '#[cfg(all(test, target_os = "macos"))]\n'
        "#[allow(clippy::unwrap_used)]\n"
        'mod mac_tests {\n    /* } */\n    const S: &str = r#"}"#;\n'
        + "    #[test] fn t() {}\n" * 100
        + "}\n",
        encoding="utf-8",
    )
    git(repo, "commit", "-qam", "long-cfg-all-tests")
    code, out = run(repo, capsys, "--base", "main~1", "--strict-length")
    assert code == 1
    assert "inline mod tests is 106 lines" in out


def test_find_cargo_falls_back_to_rustup_and_strips_claude_config_dir(tmp_path: Path) -> None:
    bin_dir = tmp_path / ".rustup" / "toolchains" / "stable-test" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("cargo", "cargo.exe"):
        cargo_path = bin_dir / name
        cargo_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        cargo_path.chmod(0o755)

    env = {"PATH": str(tmp_path / "empty"), "CLAUDE_CONFIG_DIR": "/tmp/custom-claude"}
    found, clean = review_checks._find_cargo(env, home=tmp_path)  # pyright: ignore[reportPrivateUsage]
    assert found is not None
    assert Path(found).parent.resolve() == bin_dir.resolve()
    assert "CLAUDE_CONFIG_DIR" not in clean
    assert clean["PATH"].split(review_checks.os.pathsep)[0] == str(bin_dir)


def test_parallel_all_reports_per_check_exit_codes_and_failure_tail(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_repo(tmp_path)
    recorded_cmds: list[tuple[str, list[str]]] = []

    def fake_resolve(name: str) -> str:
        return f"/fake/{name}"

    def fake_run(
        name: str,
        cmd: list[str],
        cwd: Path,
        env: dict[str, str] | None = None,
        *,
        extract_note: bool = False,
    ) -> review_checks.CheckResult:
        del cwd, env
        recorded_cmds.append((name, cmd))
        if name == "pyright":
            long_err = "\n".join(f"err line {i}" for i in range(80))
            return review_checks.CheckResult(name, 2, 1.2, long_err)
        if name == "pytest":
            return review_checks.CheckResult(
                name,
                0,
                0.5,
                "test_a.py .\n1 passed in 0.10s",
                "1 passed in 0.10s" if extract_note else "",
            )
        return review_checks.CheckResult(name, 0, 0.1, "")

    monkeypatch.setattr(review_checks, "_resolve_tool", fake_resolve)
    monkeypatch.setattr(review_checks, "_run_command_check", fake_run)

    code, out = run(
        tmp_path,
        capsys,
        "--all",
        "--pytest",
        "tests/test_a.py",
        "--xdist",
        "4",
    )
    assert code == 1
    assert "[PASS] review_checks (exit=0," in out
    assert "[PASS] ruff format (exit=0," in out
    assert "[PASS] ruff check (exit=0," in out
    assert "[FAIL] pyright (exit=2," in out
    assert "[PASS] pytest (exit=0," in out
    assert "1 passed in 0.10s" in out
    assert "--- FAIL: pyright (exit=2) ---" in out
    assert "... (20 earlier lines omitted)" in out
    assert "err line 79" in out
    assert "cargo" not in out
    pytest_cmd = dict(recorded_cmds)["pytest"]
    assert pytest_cmd == ["/fake/pytest", "-n", "4", "--dist", "worksteal", "tests/test_a.py"]


def test_parallel_cargo_runs_only_when_requested_and_clears_claude_config_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_repo(tmp_path)
    (tmp_path / "apps" / "tray").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/tmp/leaked-claude")
    seen: list[tuple[str, list[str], dict[str, str] | None]] = []

    def fake_find_cargo(
        env: dict[str, str], home: Path | None = None
    ) -> tuple[str | None, dict[str, str]]:
        del home
        return "/fake/cargo", review_checks._strip_env_key(env, "CLAUDE_CONFIG_DIR")  # pyright: ignore[reportPrivateUsage]

    def fake_run(
        name: str,
        cmd: list[str],
        cwd: Path,
        env: dict[str, str] | None = None,
        *,
        extract_note: bool = False,
    ) -> review_checks.CheckResult:
        del cwd, extract_note
        seen.append((name, cmd, env))
        out_text = (
            "test result: ok. 1 passed; 0 failed; 0 ignored; 949 filtered out;"
            if "test" in cmd
            else ""
        )
        return review_checks.CheckResult(name, 0, 0.2, out_text)

    monkeypatch.setattr(review_checks, "_find_cargo", fake_find_cargo)
    monkeypatch.setattr(review_checks, "_run_command_check", fake_run)

    code, out = run(tmp_path, capsys, "--cargo", "--cargo-test", "reload_guidance")
    assert code == 0, out
    assert [name for name, _, _ in seen] == [
        "cargo fmt",
        "cargo clippy",
        "cargo test reload_guidance",
    ]
    assert seen[2][1] == ["/fake/cargo", "test", "reload_guidance"]
    assert "test result: ok. 1 passed;" in out
    assert all(env is not None and "CLAUDE_CONFIG_DIR" not in env for _, _, env in seen)


def test_cargo_test_filter_matching_zero_tests_fails(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_repo(tmp_path)
    (tmp_path / "apps" / "tray").mkdir(parents=True)

    def fake_find(
        env: dict[str, str], home: Path | None = None
    ) -> tuple[str | None, dict[str, str]]:
        del home
        return "/fake/cargo", dict(env)

    def fake_run(
        name: str,
        cmd: list[str],
        cwd: Path,
        env: dict[str, str] | None = None,
        *,
        extract_note: bool = False,
    ) -> review_checks.CheckResult:
        del cmd, cwd, env, extract_note
        return review_checks.CheckResult(
            name, 0, 0.1, "test result: ok. 0 passed; 0 failed; 950 filtered out;"
        )

    monkeypatch.setattr(review_checks, "_find_cargo", fake_find)
    monkeypatch.setattr(review_checks, "_run_command_check", fake_run)
    code, out = run(tmp_path, capsys, "--cargo-test", "no_such_test_typo")
    assert code == 1
    assert "[FAIL] cargo test no_such_test_typo (exit=1," in out
    assert "matched 0 tests" in out


def test_run_command_check_merges_stderr_and_stdout_in_order(tmp_path: Path) -> None:
    script = (
        "import sys; "
        "[print(f'Compiling crate {i}', file=sys.stderr, flush=True) for i in range(80)]; "
        "print('FAILED test_panic_here', flush=True); "
        "sys.exit(101)"
    )
    res = review_checks._run_command_check(  # pyright: ignore[reportPrivateUsage]
        "cargo test", [sys.executable, "-c", script], tmp_path
    )
    assert res.returncode == 101
    tail = review_checks._tail_lines(res.output)  # pyright: ignore[reportPrivateUsage]
    assert "FAILED test_panic_here" in tail


def test_xdist_requires_pytest(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        review_checks.main(["--root", str(tmp_path), "--xdist", "4"])


def test_cjk_diff_blocks_bare_rust_and_allows_bilingual_comments_and_tests(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tray = repo / "apps" / "tray" / "src"
    (tray / "rules").mkdir(parents=True)
    (tray / "foo").mkdir(parents=True)
    (tray / "tests").mkdir(parents=True)
    # Allowed cases: bilingual single/multiline, comments, inline tests, test files, rules/roles.rs.
    (tray / "allowed.rs").write_text(
        "// 中文行注释\n"
        "/* 中文块注释 */\n"
        "fn ok(lang: &str, english: bool) {\n"
        '    let _a = text("保存失败", "Failed to save");\n'
        "    let _b = crate::preferences::general::text(\n"
        '        "先重连宿主",\n'
        '        "Reconnect host first",\n'
        "    );\n"
        '    let _c = text(english, "系统通知失败", "Notification failed");\n'
        "    let _d = text_for(\n"
        "        lang,\n"
        '        "读取配置失败",\n'
        '        "Failed to read config",\n'
        "    );\n"
        "}\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        '    const S: &str = "内联测试中文";\n'
        "}\n"
        "#[cfg(test)]\n"
        "#[test]\n"
        "fn inline_single_test() {\n"
        '    let _ = "单个内联测试中文";\n'
        "}\n",
        encoding="utf-8",
    )
    (tray / "rules" / "roles.rs").write_text(
        'const LEGACY_LINE: &str = "历史迁移表中文";\n', encoding="utf-8"
    )
    (tray / "foo" / "tests.rs").write_text('const T: &str = "测试文件中文";\n', encoding="utf-8")
    (tray / "foo" / "bar_tests.rs").write_text(
        'const T: &str = "测试文件中文";\n', encoding="utf-8"
    )
    (tray / "tests" / "case.rs").write_text('const T: &str = "测试目录中文";\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "rust-allowed")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 0, out

    # Disallowed cases: bare string, single-arg text(), Chinese-Chinese pair, empty en, prod cfg.
    (tray / "bad.rs").write_text(
        "fn bad(e: &str) -> String {\n"
        '    let _a = "裸中文错误";\n'
        '    let _b = text("单参裸中文");\n'
        '    let _c = text("中文一", "中文二");\n'
        '    let _d = text("缺英文", "");\n'
        '    format!("失败：{e}")\n'
        "}\n"
        "#[cfg(any(windows, test))]\n"
        "fn win_prod() {\n"
        '    let _ = "生产分支裸中文";\n'
        "}\n",
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "rust-bad")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 1
    for line_no in (2, 3, 4, 5, 6, 10):
        assert f"apps/tray/src/bad.rs:{line_no}: bare CJK string added" in out


def test_cjk_diff_blocks_bare_python_and_allows_comments_docstrings_regex_and_excluded(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    srv = repo / "src" / "agentnave"
    srv.mkdir(parents=True)
    (srv / "allowed.py").write_text(
        '"""模块中文文档字符串。"""\n'
        "import re\n"
        "# 中文注释\n"
        'SECRET_RE = r"(?:密码|口令)"\n'
        'SECTION_PATTERNS: dict[str, str] = {"conclusion": r"conclusion|结论"}\n'
        "class Checker:\n"
        '    """类中文文档字符串。"""\n'
        "    def run(self, text: str) -> bool:\n"
        '        """函数中文文档字符串。"""\n'
        '        pat = re.compile(r"(?:结论|总结)[:：]")\n'
        '        return bool(pat.search(text) or re.match(pattern=r"阻塞", string=text))\n',
        encoding="utf-8",
    )
    (srv / "wait_task_status.py").write_text('MSG = "等待状态豁免"\n', encoding="utf-8")
    (srv / "dispatch_prompt.py").write_text('PROMPT = "派发提示词豁免"\n', encoding="utf-8")
    (srv / "orchestration_rules.json").write_text('{"rule": "编排规则豁免"}\n', encoding="utf-8")
    (srv / "test_internal.py").write_text('MSG = "测试文件豁免"\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "py-allowed")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 0, out

    (srv / "bad.py").write_text(
        "import re\n"
        "def fail(err: str) -> str:\n"
        '    if err == "x":\n'
        '        raise ValueError("参数无效")\n'
        '    cleaned = re.sub(r"旧词", "裸中文替换", err)\n'
        '    return f"任务失败：{cleaned}"\n',
        encoding="utf-8",
    )
    (srv / "review_seats.json").write_text('{"label": "新增裸中文"}\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "py-bad")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 1
    assert "src/agentnave/bad.py:4: bare CJK string added" in out
    assert "src/agentnave/bad.py:5: bare CJK string added" in out
    assert "src/agentnave/bad.py:6: bare CJK string added" in out
    assert "src/agentnave/review_seats.json:1: bare CJK string added" in out


def test_cjk_diff_ratchet_never_blocks_preexisting_cjk_lines(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tray = repo / "apps" / "tray" / "src"
    srv = repo / "src" / "agentnave"
    tray.mkdir(parents=True)
    srv.mkdir(parents=True)
    (tray / "legacy.rs").write_text('const OLD: &str = "存量中文";\n', encoding="utf-8")
    (srv / "legacy.py").write_text('OLD_ERR = "存量错误"\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "legacy-base")

    # Touch both files with only English code and Chinese comments; existing bare CJK must pass.
    (tray / "legacy.rs").write_text(
        'const OLD: &str = "存量中文";\n// 新增中文注释\nconst NEW: &str = "English only";\n',
        encoding="utf-8",
    )
    (srv / "legacy.py").write_text(
        'OLD_ERR = "存量错误"\n# 新增中文注释\nNEW_ERR = "English only"\n',
        encoding="utf-8",
    )
    git(repo, "commit", "-qam", "touch-legacy-safely")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 0, out


def test_json_catalog_preserves_existing_cjk_only(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = repo / "src/agentnave/catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[{"zh":"原文"}]\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "old catalog")
    base = "catalog-base"
    git(repo, "branch", base)
    for record, allowed in [
        ('{"zh":"原文","en":"Original"}', True),
        ('{"zh":"原文","en":"新增"}', False),
        ('{"zh":"修改","en":"Original"}', False),
        ('{"zh":"原文","新增":"Original"}', False),
        ('{"zh":"新增","zh":"原文"}', False),
    ]:
        path.write_text(f"[{record}]\n", encoding="utf-8")
        git(repo, "commit", "-qam", "add translation")
        code, out = run(repo, capsys, "--base", base)
        assert (code == 0) == allowed, out
        if not allowed:
            assert "catalog.json:1: bare CJK" in out


def test_cjk_diff_rust_cfg_test_field_does_not_skip_subsequent_prod_impl(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """G2: #[cfg(test)] struct field (with or without trailing comma) must not swallow impl."""
    tray = repo / "apps" / "tray" / "src"
    tray.mkdir(parents=True)
    (tray / "probe.rs").write_text(
        "struct Probe {\n"
        "    #[cfg(test)]\n"
        "    fixed: bool,\n"
        "}\n"
        "impl Probe {\n"
        "    #[cfg(test)]\n"
        "    fn helper<A, B>() {\n"
        '        let _ = "泛型测试辅助中文";\n'
        "    }\n"
        "    fn refresh(&mut self) -> &'static str {\n"
        '        "生产实现漏检中文"\n'
        "    }\n"
        "}\n"
        "struct NoComma {\n"
        "    #[cfg(test)]\n"
        "    hits: usize\n"
        "}\n"
        "impl NoComma {\n"
        "    fn finish(&mut self) -> &'static str {\n"
        '        "无尾逗号后生产中文"\n'
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "rust-cfg-test-field")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 1
    assert "apps/tray/src/probe.rs:11: bare CJK string added" in out
    assert "apps/tray/src/probe.rs:20: bare CJK string added" in out
    assert "probe.rs:8:" not in out


def test_cjk_diff_rust_string_delimiters_do_not_corrupt_brace_or_arg_parsing(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """G3 + S3: string literals containing {, }, , do not break parsing; voice/live.rs excluded."""
    tray = repo / "apps" / "tray" / "src"
    (tray / "voice").mkdir(parents=True)
    (tray / "delims.rs").write_text(
        "fn ok(lang: &str) {\n"
        '    let _a = text("用逗号分隔：{", "Separate with , {");\n'
        '    let _b = text_for(lang, "右括号 }", "Closing brace }");\n'
        '    let _c = text("单字符逗号", ",");\n'
        "}\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        '    const CLOSE: &str = "}";\n'
        '    const MSG: &str = "右大括号字符串后的测试中文";\n'
        "}\n",
        encoding="utf-8",
    )
    (tray / "voice" / "live.rs").write_text(
        'const PHRASE: &str = "语音真机测试中文";\n', encoding="utf-8"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "rust-string-delims-and-voice-live")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 1
    # _c has "," (no ASCII letters) so it must still be rejected; _a, _b, tests, voice/live pass.
    assert "apps/tray/src/delims.rs:4: bare CJK string added" in out
    for allowed_line in (2, 3, 9):
        assert f"delims.rs:{allowed_line}:" not in out
    assert "voice/live.rs" not in out


def test_cjk_diff_invalid_base_fails_and_diff_noprefix_is_overridden(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """D4/S2: invalid base must not silently pass; diff.noprefix=true must not bypass check."""
    code, out = run(repo, capsys, "--base", "nonexistent-base-ref")
    assert code == 1
    assert "CJK diff check failed: cannot diff against" in out

    git(repo, "config", "diff.noprefix", "true")
    tray = repo / "apps" / "tray" / "src"
    tray.mkdir(parents=True)
    (tray / "noprefix.rs").write_text('const X: &str = "前缀关闭时仍须拦截";\n', encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "noprefix-bare-cjk")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 1
    assert "apps/tray/src/noprefix.rs:1: bare CJK string added" in out


def test_cjk_diff_python_bilingual_pairing_and_strict_non_paired_rejection(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """G1: accept paired if-zh returns & zh/en dicts; still block unpaired raises & prompts."""
    # Real isolated/prompts.py must have zero false positives when all its lines are scanned.
    real_prompts = (
        Path(__file__).resolve().parents[1] / "src" / "agentnave" / "isolated" / "prompts.py"
    )
    real_src = real_prompts.read_text(encoding="utf-8")
    all_lines = set(range(1, len(real_src.splitlines()) + 1))
    assert review_checks._scan_python_cjk_lines(real_src, all_lines) == []  # pyright: ignore[reportPrivateUsage]

    srv = repo / "src" / "agentnave"
    srv.mkdir(parents=True)
    (srv / "paired_ok.py").write_text(
        'LABELS = {"zh": "保存失败", "en": "Failed to save"}\n'
        "def prompt(zh: bool, read_only: bool) -> str:\n"
        "    if zh:\n"
        '        base = "隔离目录说明。"\n'
        "        if read_only:\n"
        "            return base\n"
        '        return f"{base}请在此提交。"\n'
        '    header = "Isolated directory instructions."\n'
        "    if read_only:\n"
        "        return header\n"
        '    return f"{header} Commit locally here."\n'
        "def short(zh: bool) -> str:\n"
        '    return "中文提示" if zh else "English prompt"\n',
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "py-paired-ok")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 0, out

    (srv / "paired_bad.py").write_text(
        'EMPTY_EN = {"zh": "空英文", "en": ""}\n'
        'ZH_EN = {"zh": "中文一", "en": "中文二"}\n'
        'ONLY_ZH = {"zh": "缺英文"}\n'
        "def mixed_with_unpaired_raise(zh: bool, bad: bool) -> str:\n"
        "    if bad:\n"
        '        raise ValueError("函数前非配对报错")\n'
        "    if zh:\n"
        "        if bad:\n"
        '            raise ValueError("分支内非配对报错")\n'
        '        return "中文返回"\n'
        '    return "English return"\n'
        "def broken_en_branch(zh: bool) -> str:\n"
        "    if zh:\n"
        '        return "中文分支"\n'
        '    return ""\n'
        "def missing_en_return(zh: bool, flag: bool) -> str:\n"
        "    if zh:\n"
        "        if flag:\n"
        '            return "中文一"\n'
        '        return "中文二"\n'
        '    return "Only one English return"\n'
        "def bare_prompt() -> str:\n"
        '    return "无双语的提示词"\n',
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "py-paired-bad")
    code, out = run(repo, capsys, "--base", "main~1")
    assert code == 1
    for ln in (1, 2, 3, 6, 9, 14, 19, 20, 23):
        assert f"src/agentnave/paired_bad.py:{ln}: bare CJK string added" in out
    assert "paired_bad.py:10:" not in out
    assert "pair with English" in out
