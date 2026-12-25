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
