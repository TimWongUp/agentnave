"""Deterministic checks run before dispatching reviewers (see REVIEW.md).

1. ADR index (when `docs/adr/` exists): every `docs/adr/NNNN-*.md` is listed once in
   `docs/adr/README.md` and every row links an existing file; each ADR's status line matches its
   row; every ADR an ADR header says it supersedes, revises or supplements lists it in the index.
2. Markdown links: relative links in root and `docs/` / `apps/tray/` agent docs resolve on disk.
3. Length hints (only with `--base`): functions over 100 lines (Python, by `ast`), production
   files over 1000 lines, and Rust inline `#[cfg(test)] mod tests` blocks over 100 lines that the
   diff from the base newly creates. Hints never fail the run unless `--strict-length` is given.
4. CJK diff ratchet (only with `--base`): newly added non-comment code lines in `apps/tray/src/`
   and `src/agentnave/` must not introduce bare CJK strings (excluding tests, allowlisted legacy
   files, Rust paired `text()`/`text_for()` calls, Python docstrings, and regex patterns).
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADR_DIR = Path("docs/adr")
CURRENT_STATUSES = ("已接受", "部分修订", "部分取代")
MAX_FUNCTION_LINES = 100
MAX_FILE_LINES = 1000
MAX_RUST_INLINE_TEST_LINES = 100
CODE_SUFFIXES = {".py", ".rs", ".js", ".mjs", ".ts"}
MD_LINK = re.compile(r"\[[^\]]+\]\(([^)\n]+)\)")
URL_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
INLINE_CODE = re.compile(r"(`+)(?:(?!\1).)*?\1")
RUST_CFG_TEST = re.compile(r"#\[cfg\([^]]*\btest\b[^]]*\)\]")
RUST_CFG_NOT_TEST = re.compile(r"\bnot\s*\(\s*test\s*\)")
RUST_MOD_OPEN = re.compile(r"\bmod\s+[A-Za-z_][A-Za-z0-9_]*\s*\{")
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
DIFF_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
RUST_TEST_ATTR = re.compile(
    r"#\[(?:cfg\(\s*(?:test|all\([^]]*\btest\b[^]]*\))\s*\)|(?:[A-Za-z_][A-Za-z0-9_]*::)*test)\]"
)
RUST_STR_RE = re.compile(r'"(?:\\[\s\S]|[^"\\])*"')
RUST_LEX_RE = re.compile(
    r"(?P<nl>\n)|(?P<ws>[ \t\r]+)|(?P<line_comment>//[^\n]*)|(?P<block_open>/\*)"
    r"|(?P<attr>#!?\[)|(?P<raw_str>(?:b|c)?r(?P<raw_hashes>#*)\")"
    r"|(?P<str>(?:b|c)?\"(?:\\[\s\S]|[^\"\\])*\")"
    r"|(?P<char>'(?:\\[^'\n]+|[^'\\\n])')|(?P<ident>[A-Za-z_][A-Za-z0-9_]*)|(?P<punct>.)"
)
PY_RE_FUNCS = frozenset(
    {"compile", "match", "search", "fullmatch", "sub", "subn", "findall", "finditer", "split"}
)
PY_REGEX_NAME_RE = re.compile(r"(?:^|_)(?:re|regex|pattern|patterns|rx)$", re.I)
CJK_EXCLUDED_FILES = frozenset(
    {
        "apps/tray/src/rules/roles.rs",
        "src/agentnave/wait_task_status.py",
        "src/agentnave/dispatch_prompt.py",
        "src/agentnave/orchestration_rules.json",
    }
)
DOC_LINK_ROOTS = (
    "AGENTS.md",
    "REVIEW.md",
    "CONTRIBUTING.md",
    "README.md",
    "README.en.md",
    "docs/context/architecture.md",
    "docs/installation.md",
    "docs/studio.md",
    "docs/testing/windows-native.md",
    "docs/agents/release-process.md",
    "apps/tray/ART-SOURCES.md",
)

ADR_FILE = re.compile(r"^(\d{4})-.+\.md$")
NUMBER = re.compile(r"\b(\d{4})\b")
ADR_REF = re.compile(r"(由\s*)?\[?ADR-(\d{4})")
ROW_LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
# A header clause that declares this ADR supersedes, revises or supplements others; `修订：` with
# text after it is a dated self-revision note, and `补充见` points the other way.
FORWARD = re.compile(r"^(取代|修订|补充)(?!见)[^：]")
# Text after these words names ADRs that stay as they are.
UNCHANGED = re.compile(r"不改变|沿用|继续遵循")


@dataclass
class Row:
    number: str
    link: str
    table: str  # "current" or "retired"
    status: str
    followers: set[str] = field(default_factory=set[str])


def parse_index(text: str) -> tuple[list[Row], list[str]]:
    """Rows of the two index tables, plus problems with the tables themselves."""
    rows: list[Row] = []
    problems: list[str] = []
    table = None
    for line in text.splitlines():
        if line.startswith("## "):
            title = line[3:].strip()
            table = (
                "current" if title == "现行" else "retired" if title.startswith("已取代") else None
            )
            continue
        if table is None or not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not cells or not re.fullmatch(r"\d{4}", cells[0]):
            continue
        link = ROW_LINK.search(cells[1]) if len(cells) > 1 else None
        if link is None:
            problems.append(f"docs/adr/README.md: row {cells[0]} has no link")
            continue
        if table == "current":
            if len(cells) < 4:
                problems.append(f"docs/adr/README.md: row {cells[0]} lacks columns")
                continue
            rows.append(Row(cells[0], link[1], table, cells[2], set(NUMBER.findall(cells[3]))))
        else:
            if len(cells) < 3:
                problems.append(f"docs/adr/README.md: row {cells[0]} lacks columns")
                continue
            rows.append(Row(cells[0], link[1], table, "", set(NUMBER.findall(cells[2]))))
    return rows, problems


def header_lines(text: str) -> list[str]:
    """The lines between the title and the first section heading."""
    lines = text.splitlines()[1:]
    head: list[str] = []
    for line in lines:
        if line.startswith("## "):
            break
        head.append(line)
    return head


def status_of(head: list[str]) -> str | None:
    for line in head:
        if line.startswith("- 状态："):
            return line.removeprefix("- 状态：").strip()
    return None


def forward_refs(head: list[str]) -> set[str]:
    """ADR numbers this header says it supersedes, revises or supplements."""
    refs: set[str] = set()
    in_list = False
    for line in head:
        nested = line.startswith("  ") and line.lstrip().startswith("- ")
        if nested:
            if in_list:
                refs |= _clause_refs(line.lstrip()[2:])
            continue
        in_list = False
        if not line.startswith("- "):
            continue
        body = line[2:].strip()
        if re.fullmatch(r"(取代|修订|补充)：", body):
            in_list = True
            continue
        for clause in body.split("；"):
            clause = clause.strip()
            if FORWARD.match(clause):
                refs |= _clause_refs(clause)
    return refs


def _clause_refs(clause: str) -> set[str]:
    clause = UNCHANGED.split(clause)[0]
    return {number for by, number in ADR_REF.findall(clause) if not by}


def check_adrs(root: Path) -> list[str]:
    adr_dir = root / ADR_DIR
    index = adr_dir / "README.md"
    if not adr_dir.is_dir() and not index.exists():
        return []
    if not index.is_file():
        return ["docs/adr/README.md: missing ADR index"]
    rows, problems = parse_index(index.read_text(encoding="utf-8"))
    files = {
        match[1]: path.name
        for path in sorted(adr_dir.glob("*.md"))
        if (match := ADR_FILE.match(path.name))
    }
    by_number: dict[str, Row] = {}
    for row in rows:
        if row.number in by_number:
            problems.append(f"docs/adr/README.md: ADR-{row.number} is listed twice")
        by_number[row.number] = row
        if row.link not in files.values() or not row.link.startswith(row.number):
            problems.append(f"docs/adr/README.md: ADR-{row.number} links missing {row.link}")
    for number, name in files.items():
        if number not in by_number:
            problems.append(f"docs/adr/{name}: missing from docs/adr/README.md")

    for number, name in files.items():
        head = header_lines((adr_dir / name).read_text(encoding="utf-8"))
        row = by_number.get(number)
        if row is not None:
            problems += _status_problems(name, status_of(head), row)
        for target in sorted(forward_refs(head)):
            listed = by_number.get(target)
            if listed is None:
                problems.append(
                    f"docs/adr/{name}: header changes ADR-{target}, which is not indexed"
                )
            # A retired ADR's row names only what retired it; its status line is checked above.
            elif listed.table == "current" and target != number and number not in listed.followers:
                problems.append(
                    f"docs/adr/{name}: header changes ADR-{target}, "
                    f"but that index row's 后续修订或补充 lacks {number}"
                )
    return problems


def _status_problems(name: str, status: str | None, row: Row) -> list[str]:
    if status is None:
        return [f"docs/adr/{name}: no `- 状态：` line"]
    word = next((w for w in CURRENT_STATUSES if status.startswith(w)), None)
    if row.table == "current":
        if word != row.status:
            return [f"docs/adr/{name}: status {status[:20]!r} but index says {row.status!r}"]
        return []
    if word is not None or not status.startswith(("已被", "已撤销")):
        return [f"docs/adr/{name}: status {status[:20]!r} but index lists it as retired"]
    first = ADR_REF.search(status)
    if first is not None and first[2] not in row.followers:
        return [f"docs/adr/{name}: retired by ADR-{first[2]}, but its index row does not say so"]
    return []


def _strip_markdown_fences(text: str) -> str:
    """Remove GFM fenced code blocks (closing fence may be longer than opening fence)."""
    out: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip(" \t")
        if not fence_char:
            match = re.match(r"(`{3,}|~{3,})", stripped)
            if match:
                fence_char = match.group(1)[0]
                fence_len = len(match.group(1))
                continue
            out.append(line)
        else:
            close = re.match(rf"({re.escape(fence_char)}{{{fence_len},}})[ \t]*\r?\n?$", stripped)
            if close:
                fence_char = ""
                fence_len = 0
    return "".join(out)


def _extract_markdown_target(raw: str) -> str:
    s = raw.strip()
    if s.startswith("<"):
        end = s.find(">")
        if end != -1:
            return s[1:end].split("#", 1)[0].strip()
    # Strip optional GFM link title separated by whitespace (`path "title"` / `'title'` / `(title)`).
    dest = s.split(None, 1)[0] if s else ""
    return dest.split("#", 1)[0].strip()


def check_markdown_links(root: Path) -> list[str]:
    """Verify relative markdown links in repo-dev docs resolve to existing files."""
    problems: list[str] = []
    for rel in DOC_LINK_ROOTS:
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        cleaned = INLINE_CODE.sub(" ", _strip_markdown_fences(text))
        for match in MD_LINK.finditer(cleaned):
            target = _extract_markdown_target(match.group(1))
            if not target or URL_SCHEME.match(target):
                continue
            if not (path.parent / target).resolve().exists():
                problems.append(f"{rel}: broken link target {target!r}")
    return problems


def _is_rust_cfg_test(line: str) -> bool:
    return bool(RUST_CFG_TEST.search(line)) and not bool(RUST_CFG_NOT_TEST.search(line))


def _rust_block_end(lines: list[str], start_line: int) -> int:
    """Find closing line index of the Rust `{ ... }` block starting on `start_line`."""
    depth = 0
    block_comment = 0
    raw_hashes: int | None = None
    in_string = False
    for cur in range(start_line, len(lines)):
        line = lines[cur]
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            if block_comment > 0:
                if ch == "/" and i + 1 < n and line[i + 1] == "*":
                    block_comment += 1
                    i += 2
                elif ch == "*" and i + 1 < n and line[i + 1] == "/":
                    block_comment -= 1
                    i += 2
                else:
                    i += 1
            elif raw_hashes is not None:
                if ch == '"' and line[i + 1 : i + 1 + raw_hashes] == "#" * raw_hashes:
                    i += 1 + raw_hashes
                    raw_hashes = None
                else:
                    i += 1
            elif in_string:
                if ch == "\\" and i + 1 < n:
                    i += 2
                elif ch == '"':
                    in_string = False
                    i += 1
                else:
                    i += 1
            else:
                if ch == "/" and i + 1 < n and line[i + 1] == "/":
                    break
                if ch == "/" and i + 1 < n and line[i + 1] == "*":
                    block_comment = 1
                    i += 2
                    continue
                if ch in ("r", "b") and (
                    i == 0 or not (line[i - 1].isalnum() or line[i - 1] == "_")
                ):
                    raw_m = re.match(r"b?r(#*)\"", line[i:])
                    if raw_m:
                        raw_hashes = len(raw_m.group(1))
                        i += raw_m.end()
                        continue
                if ch == '"':
                    in_string = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                i += 1
        if depth <= 0 and block_comment == 0 and raw_hashes is None and not in_string:
            return cur
    return len(lines) - 1


def rust_inline_test_lines(source: str) -> int:
    """Max line count of any inline `#[cfg(...test...)] mod <name> { ... }` block in a Rust file."""
    lines = source.splitlines()
    longest = 0
    idx = 0
    total = len(lines)
    while idx < total:
        if not _is_rust_cfg_test(lines[idx]):
            idx += 1
            continue
        start = idx
        probe = idx
        mod_line: int | None = None
        while probe < total:
            stripped = lines[probe].strip()
            if RUST_MOD_OPEN.search(lines[probe]):
                mod_line = probe
                break
            if probe == start or not stripped or stripped.startswith(("#[", "//")):
                probe += 1
                continue
            break
        if mod_line is None:
            idx += 1
            continue
        end = _rust_block_end(lines, mod_line)
        longest = max(longest, end - start + 1)
        idx = end + 1
    return longest


def git(root: Path, *args: str) -> str | None:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout if result.returncode == 0 else None


def function_lengths(source: str) -> dict[str, int]:
    """Qualified name → line count for every function in a Python module."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    lengths: dict[str, int] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                name = f"{prefix}{child.name}"
                if not isinstance(child, ast.ClassDef):
                    lengths[name] = (child.end_lineno or child.lineno) - child.lineno + 1
                visit(child, f"{name}.")

    visit(tree, "")
    return lengths


def is_production(path: str) -> bool:
    p = Path(path)
    if p.suffix not in CODE_SUFFIXES:
        return False
    return not ("tests" in p.parts or p.name.startswith("test_") or p.name == "tests.rs")


def length_hints(root: Path, base: str) -> list[str]:
    merge_base = (git(root, "merge-base", base, "HEAD") or base).strip()
    changed = git(root, "diff", "--name-status", "-M", "--diff-filter=AMR", merge_base, "HEAD")
    if changed is None:
        return [f"length hints skipped: cannot diff against {base}"]
    hints: list[str] = []
    for line in changed.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0]
        if status.startswith("R") and len(parts) >= 3:
            old_path, path = parts[1], parts[2]
        else:
            old_path, path = parts[1], parts[1]
        if not is_production(path):
            continue
        new = git(root, "show", f"HEAD:{path}")
        if new is None:
            continue
        old = git(root, "show", f"{merge_base}:{old_path}") or ""
        new_lines, old_lines = len(new.splitlines()), len(old.splitlines())
        if new_lines > MAX_FILE_LINES >= old_lines:
            hints.append(f"{path}: file grows to {new_lines} lines (limit {MAX_FILE_LINES})")
        if path.endswith(".py"):
            before = function_lengths(old)
            for name, lines in function_lengths(new).items():
                if lines > MAX_FUNCTION_LINES >= before.get(name, 0):
                    hints.append(
                        f"{path}: function {name} is {lines} lines (limit {MAX_FUNCTION_LINES})"
                    )
        if path.endswith(".rs"):
            new_inline = rust_inline_test_lines(new)
            old_inline = rust_inline_test_lines(old)
            if new_inline > MAX_RUST_INLINE_TEST_LINES >= old_inline:
                hints.append(
                    f"{path}: inline mod tests is {new_inline} lines "
                    f"(limit {MAX_RUST_INLINE_TEST_LINES}; move to <module>/tests.rs)"
                )
    return hints


def _parse_diff_added_cjk_lines(diff_text: str) -> dict[str, set[int]]:
    added: dict[str, set[int]] = {}
    has_cjk: set[str] = set()
    cur_file, cur_line = "", 0
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            t = raw[4:].strip()
            cur_file, cur_line = (t[2:] if t.startswith("b/") else ""), 0
        elif not cur_file:
            continue
        elif hunk := DIFF_HUNK.match(raw):
            cur_line = int(hunk.group(1))
        elif cur_line > 0 and raw.startswith("+"):
            added.setdefault(cur_file, set()).add(cur_line)
            if CJK_RE.search(raw[1:]):
                has_cjk.add(cur_file)
            cur_line += 1
        elif cur_line > 0 and not raw.startswith(("-", "\\")):
            cur_line += 1
    return {p: lines for p, lines in added.items() if p in has_cjk}


def _tokenize_rust(source: str) -> list[tuple[str, str, int, int]]:
    tokens: list[tuple[str, str, int, int]] = []
    i, n, line = 0, len(source), 1
    while i < n and (m := RUST_LEX_RE.match(source, i)):
        kind, text = m.lastgroup, m.group()
        if kind in ("nl", "ws", "line_comment", "char"):
            line, i = line + (kind == "nl"), m.end()
        elif kind == "block_open":
            depth, i = 1, m.end()
            while i < n and depth > 0:
                if source[i : i + 2] in ("/*", "*/"):
                    depth, i = depth + (1 if source[i] == "/" else -1), i + 2
                else:
                    line, i = line + (source[i] == "\n"), i + 1
        elif kind == "attr":
            start, start_line, depth, i = i, line, 1, m.end()
            while i < n and depth > 0:
                if source[i] == '"' and (sm := RUST_STR_RE.match(source, i)):
                    line, i = line + sm.group().count("\n"), sm.end()
                else:
                    depth += (source[i] == "[") - (source[i] == "]")
                    line, i = line + (source[i] == "\n"), i + 1
            tokens.append(("ATTR", source[start:i], start_line, line))
        elif kind in ("raw_str", "str"):
            start_line = line
            if kind == "raw_str":
                delim = '"' + "#" * len(m.group("raw_hashes"))
                end_pos = source.find(delim, m.end())
                body = source[m.end() :] if end_pos == -1 else source[m.end() : end_pos]
                i = n if end_pos == -1 else end_pos + len(delim)
            else:
                body, i = text[text.find('"') + 1 : -1], m.end()
            line += body.count("\n")
            tokens.append(("STRING", body, start_line, line))
        else:
            tokens.append(("IDENT" if kind == "ident" else "PUNCT", text, line, line))
            i = m.end()
    return tokens


def _rust_test_token_indices(tokens: list[tuple[str, str, int, int]]) -> set[int]:
    in_test: set[int] = set()
    i, total = 0, len(tokens)
    while i < total:
        kind, text = tokens[i][0], tokens[i][1]
        if kind != "ATTR" or not RUST_TEST_ATTR.search(text) or RUST_CFG_NOT_TEST.search(text):
            i += 1
            continue
        j = i + 1
        while j < total and tokens[j][0] == "ATTR":
            j += 1
        nest = 0
        while j < total and not (nest == 0 and tokens[j][1] in ("{", ";")):
            nest += (tokens[j][1] in ("(", "[")) - (tokens[j][1] in (")", "]") and nest > 0)
            j += 1
        end = j
        if end < total and tokens[end][1] == "{":
            depth = 0
            while end < total:
                depth += (tokens[end][1] == "{") - (tokens[end][1] == "}")
                if depth == 0:
                    break
                end += 1
        in_test.update(range(i, min(end + 1, total)))
        i = end + 1
    return in_test


def _rust_bilingual_token_indices(tokens: list[tuple[str, str, int, int]]) -> set[int]:
    allowed: set[int] = set()
    total = len(tokens)
    for i, (kind, text, _, _) in enumerate(tokens):
        if (
            kind != "IDENT"
            or text not in ("text", "text_for")
            or i + 1 >= total
            or tokens[i + 1][1] != "("
        ):
            continue
        args: list[tuple[int, int]] = []
        depth, arg_start, j = 1, i + 2, i + 2
        while j < total and depth > 0:
            t = tokens[j][1]
            depth += (t in ("(", "[", "{")) - (t in (")", "]", "}"))
            if (depth == 0 and arg_start < j) or (t == "," and depth == 1):
                args.append((arg_start, j))
                arg_start = j + 1
            j += 1
        if (text == "text" and len(args) == 2) or len(args) == 3:
            zh_t = [t[1] for t in tokens[args[-2][0] : args[-2][1]] if t[0] == "STRING"]
            en_t = [t[1] for t in tokens[args[-1][0] : args[-1][1]] if t[0] == "STRING"]
            if (
                any(CJK_RE.search(s) for s in zh_t)
                and en_t
                and all(not CJK_RE.search(s) for s in en_t)
                and any(ASCII_LETTER_RE.search(s) for s in en_t)
            ):
                allowed.update(range(args[-2][0], args[-2][1]))
    return allowed


def _matching_added_cjk_lines(lines: list[str], start: int, end: int, added: set[int]) -> list[int]:
    return [
        ln
        for ln in range(start, end + 1)
        if ln in added and 1 <= ln <= len(lines) and CJK_RE.search(lines[ln - 1])
    ]


def _scan_rust_cjk_lines(source: str, added_lines: set[int]) -> list[int]:
    tokens = _tokenize_rust(source)
    skip = _rust_test_token_indices(tokens) | _rust_bilingual_token_indices(tokens)
    lines = source.splitlines()
    return sorted(
        {
            ln
            for idx, (kind, text, s, e) in enumerate(tokens)
            if kind == "STRING" and idx not in skip and CJK_RE.search(text)
            for ln in _matching_added_cjk_lines(lines, s, e, added_lines)
        }
    )


def _scan_python_cjk_lines(source: str, added_lines: set[int]) -> list[int]:
    lines = source.splitlines()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [
            ln
            for ln in _matching_added_cjk_lines(lines, 1, len(lines), added_lines)
            if not lines[ln - 1].lstrip().startswith("#")
        ]
    allowed: set[int] = set()
    strings: list[ast.Constant] = []

    def mark(n: ast.AST | None) -> None:
        if n is not None:
            allowed.update(
                id(c)
                for c in ast.walk(n)
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
            )

    def has_re_name(targets: list[ast.AST]) -> bool:
        return any(
            PY_REGEX_NAME_RE.search(t.id if isinstance(t, ast.Name) else t.attr)
            for t in targets
            if isinstance(t, ast.Name | ast.Attribute)
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            strings.append(node)
        elif isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            if node.body and isinstance(node.body[0], ast.Expr):
                v = node.body[0].value
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    allowed.add(id(v))
        elif isinstance(node, ast.Call):
            fn = node.func
            if (
                isinstance(fn, ast.Attribute)
                and fn.attr in PY_RE_FUNCS
                and isinstance(fn.value, ast.Name)
                and fn.value.id == "re"
            ):
                mark(node.args[0] if node.args else None)
                for kw in node.keywords:
                    if kw.arg == "pattern":
                        mark(kw.value)
        elif (isinstance(node, ast.Assign) and has_re_name(list(node.targets))) or (
            isinstance(node, ast.AnnAssign) and has_re_name([node.target])
        ):
            mark(node.value)
    return sorted(
        {
            ln
            for s in strings
            if id(s) not in allowed and isinstance(s.value, str) and CJK_RE.search(s.value)
            for ln in _matching_added_cjk_lines(
                lines, s.lineno, s.end_lineno or s.lineno, added_lines
            )
        }
    )


def check_cjk_diff(root: Path, base: str) -> list[str]:
    """Fail if diff from `base` adds bare CJK strings in `apps/tray/src/` or `src/agentnave/`."""
    merge_base = (git(root, "merge-base", base, "HEAD") or base).strip()
    diff_args = ("diff", "--unified=0", "--no-color", "--no-ext-diff", "-M", "--diff-filter=AMR")
    diff_text = git(root, *diff_args, merge_base, "HEAD", "--", "apps/tray/src", "src/agentnave")
    if not diff_text:
        return []
    problems: list[str] = []
    for path, added in sorted(_parse_diff_added_cjk_lines(diff_text).items()):
        p = Path(path)
        if (
            "tests" in p.parts
            or p.name == "tests.rs"
            or p.stem.startswith("test_")
            or p.stem.endswith(("_test", "_tests"))
            or path in CJK_EXCLUDED_FILES
        ):
            continue
        is_tray = path.startswith("apps/tray/src/") and path.endswith(".rs")
        is_srv = path.startswith("src/agentnave/") and path.endswith((".py", ".json"))
        if not (is_tray or is_srv) or (src := git(root, "show", f"HEAD:{path}")) is None:
            continue
        if is_tray:
            bad = _scan_rust_cjk_lines(src, added)
            msg = "bare CJK string added in apps/tray/src/ (use bilingual text()/text_for() pair)"
        else:
            lines = src.splitlines()
            bad = (
                _scan_python_cjk_lines(src, added)
                if path.endswith(".py")
                else _matching_added_cjk_lines(lines, 1, len(lines), added)
            )
            msg = "bare CJK string added in src/agentnave/"
        problems.extend(f"{path}:{ln}: {msg}" for ln in bad)
    return problems


MAX_FAILURE_LINES = 60


@dataclass
class CheckResult:
    name: str
    returncode: int
    elapsed: float
    output: str = ""
    note: str = ""


def _resolve_tool(name: str) -> str | None:
    venv_bin = str(Path(sys.executable).parent)
    return shutil.which(name, path=venv_bin) or shutil.which(name)


def _strip_env_key(env: dict[str, str], target: str) -> dict[str, str]:
    target_upper = target.upper()
    return {k: v for k, v in env.items() if k.upper() != target_upper}


def _find_cargo(env: dict[str, str], home: Path | None = None) -> tuple[str | None, dict[str, str]]:
    clean = _strip_env_key(env, "CLAUDE_CONFIG_DIR")
    existing = shutil.which("cargo", path=clean.get("PATH"))
    if existing:
        return existing, clean
    base = home or Path.home()
    candidates: list[Path] = [base / ".cargo" / "bin"]
    toolchains = base / ".rustup" / "toolchains"
    if toolchains.is_dir():
        dirs = sorted(
            (p / "bin" for p in toolchains.iterdir() if p.is_dir()),
            key=lambda p: (not p.parent.name.startswith("stable"), p.parent.name),
        )
        candidates.extend(dirs)
    for directory in candidates:
        if not directory.is_dir():
            continue
        found = shutil.which("cargo", path=str(directory))
        if found:
            old_path = clean.get("PATH", "")
            clean["PATH"] = f"{directory}{os.pathsep}{old_path}" if old_path else str(directory)
            return found, clean
    return None, clean


def _tail_lines(text: str, max_lines: int = MAX_FAILURE_LINES) -> str:
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    omitted = len(lines) - max_lines
    return "\n".join([f"... ({omitted} earlier lines omitted)", *lines[-max_lines:]])


CARGO_TEST_RESULT = re.compile(r"^test result:.*?(\d+)\s+passed;", re.M)


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def _run_command_check(
    name: str,
    cmd: list[str],
    cwd: Path,
    env: dict[str, str] | None = None,
    *,
    extract_note: bool = False,
) -> CheckResult:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        return CheckResult(name, 127, time.monotonic() - started, f"{cmd[0]}: {exc}")
    elapsed = time.monotonic() - started
    output = (proc.stdout or "").rstrip()
    note = ""
    if extract_note and proc.returncode == 0 and output:
        note = output.splitlines()[-1].strip()
    return CheckResult(name, proc.returncode, elapsed, output, note)


def _run_review_static(
    root: Path, base: str | None, strict_length: bool
) -> tuple[CheckResult, list[str]]:
    started = time.monotonic()
    problems = check_adrs(root) + check_markdown_links(root)
    if base:
        problems += check_cjk_diff(root, base)
    hints = length_hints(root, base) if base else []
    elapsed = time.monotonic() - started
    lines = [*(f"error: {p}" for p in problems), *(f"hint: {h}" for h in hints)]
    failed = bool(problems or (strict_length and hints))
    return CheckResult("review_checks", 1 if failed else 0, elapsed, "\n".join(lines)), hints


def _annotate_cargo_test(res: CheckResult, filt: str | None) -> CheckResult:
    if res.returncode != 0:
        return res
    summary_lines = [
        line.strip() for line in res.output.splitlines() if line.strip().startswith("test result:")
    ]
    if summary_lines:
        res.note = summary_lines[-1]
    if filt is not None:
        passed = sum(int(m.group(1)) for m in CARGO_TEST_RESULT.finditer(res.output))
        if passed == 0:
            res.returncode = 1
            res.note = ""
            extra = f"error: cargo test filter {filt!r} matched 0 tests"
            res.output = f"{res.output}\n{extra}" if res.output else extra
    return res


def _run_cargo_checks(root: Path, run_all: bool, cargo_tests: list[str]) -> list[CheckResult]:
    tray_dir = root / "apps" / "tray"
    cargo, env = _find_cargo(dict(os.environ))
    steps: list[tuple[str, list[str], str | None]] = []
    if run_all:
        steps.append(("cargo fmt", ["fmt", "--check"], None))
        steps.append(("cargo clippy", ["clippy", "--all-targets", "--", "-D", "warnings"], None))
    if cargo_tests:
        for filt in cargo_tests:
            steps.append((f"cargo test {filt}", ["test", filt], filt))
    elif run_all:
        steps.append(("cargo test", ["test"], None))
    if cargo is None:
        msg = "cargo not found in PATH or ~/.cargo/bin or ~/.rustup/toolchains/*/bin"
        return [CheckResult(name, 127, 0.0, msg) for name, _, _ in steps]
    results: list[CheckResult] = []
    for name, cargo_args, filt in steps:
        res = _run_command_check(name, [cargo, *cargo_args], tray_dir, env=env)
        if cargo_args and cargo_args[0] == "test":
            res = _annotate_cargo_test(res, filt)
        results.append(res)
    return results


def _run_parallel_checks(args: argparse.Namespace) -> int:
    root: Path = args.root
    ordered_keys: list[str] = ["review_checks"]
    futures: dict[str, concurrent.futures.Future[list[CheckResult]]] = {}
    hints_box: list[str] = []

    def review_job() -> list[CheckResult]:
        result, hints = _run_review_static(root, args.base, args.strict_length)
        hints_box.extend(hints)
        return [result]

    def tool_job(
        name: str, tool: str, tool_args: list[str], *, extract_note: bool = False
    ) -> list[CheckResult]:
        exe = _resolve_tool(tool)
        if exe is None:
            return [CheckResult(name, 127, 0.0, f"{tool}: executable not found")]
        return [_run_command_check(name, [exe, *tool_args], root, extract_note=extract_note)]

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures["review_checks"] = pool.submit(review_job)
        if args.all:
            for name, tool, tool_args in (
                ("ruff format", "ruff", ["format", "--check", "."]),
                ("ruff check", "ruff", ["check", "."]),
                ("pyright", "pyright", []),
            ):
                ordered_keys.append(name)
                futures[name] = pool.submit(tool_job, name, tool, tool_args)
        if args.pytest:
            pytest_args: list[str] = []
            if args.xdist is not None:
                pytest_args.extend(["-n", str(args.xdist), "--dist", "worksteal"])
            pytest_args.extend(args.pytest)
            ordered_keys.append("pytest")
            futures["pytest"] = pool.submit(
                tool_job, "pytest", "pytest", pytest_args, extract_note=True
            )
        if args.cargo or args.cargo_test:
            ordered_keys.append("cargo")
            futures["cargo"] = pool.submit(_run_cargo_checks, root, args.cargo, args.cargo_test)

        results: list[CheckResult] = []
        for key in ordered_keys:
            results.extend(futures[key].result())

    for hint in hints_box:
        _safe_print(f"hint: {hint}")
    failed: list[CheckResult] = []
    for res in results:
        status = "PASS" if res.returncode == 0 else "FAIL"
        suffix = f" — {res.note}" if res.note else ""
        _safe_print(f"[{status}] {res.name} (exit={res.returncode}, {res.elapsed:.1f}s){suffix}")
        if res.returncode != 0:
            failed.append(res)
    for res in failed:
        _safe_print(f"\n--- FAIL: {res.name} (exit={res.returncode}) ---")
        if res.output:
            _safe_print(_tail_lines(res.output))
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic checks run before dispatching reviewers."
    )
    parser.add_argument(
        "--base", help="ref to compare HEAD against for length hints and CJK diff ratchet"
    )
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument(
        "--strict-length", action="store_true", help="fail when a length hint is reported"
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="run ruff format, ruff check, pyright, and review_checks in parallel",
    )
    parser.add_argument(
        "--pytest",
        nargs="+",
        action="extend",
        default=[],
        metavar="TARGET",
        help="run targeted pytest targets in parallel",
    )
    parser.add_argument(
        "--xdist",
        nargs="?",
        const=4,
        type=int,
        default=None,
        metavar="N",
        help="pass `-n N --dist worksteal` to --pytest (default 4 when flag is bare)",
    )
    parser.add_argument(
        "--cargo",
        action="store_true",
        help="run tray cargo fmt/clippy/test (auto-locating cargo and clearing CLAUDE_CONFIG_DIR)",
    )
    parser.add_argument(
        "--cargo-test",
        action="append",
        default=[],
        metavar="FILTER",
        help="run `cargo test <FILTER>` in apps/tray (may be repeated)",
    )
    args = parser.parse_args(argv)

    if args.xdist is not None:
        if not args.pytest:
            parser.error("--xdist requires --pytest")
        if args.xdist < 1:
            parser.error("--xdist must be >= 1")

    if args.all or args.pytest or args.cargo or args.cargo_test:
        return _run_parallel_checks(args)

    problems = check_adrs(args.root) + check_markdown_links(args.root)
    if args.base:
        problems += check_cjk_diff(args.root, args.base)
    for problem in problems:
        print(f"error: {problem}")
    hints = length_hints(args.root, args.base) if args.base else []
    for hint in hints:
        print(f"hint: {hint}")
    if not problems:
        print("ADR index: ok")
    return 1 if problems or (args.strict_length and hints) else 0


if __name__ == "__main__":
    sys.exit(main())
