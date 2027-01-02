"""CJK diff ratchet for `apps/tray/src/` (Rust) and `src/agentnave/` (Python/JSON).

Ensures newly added non-comment code lines in production paths do not introduce bare CJK strings
(excluding test scopes, allowlisted legacy/test-only files, Rust paired `text()`/`text_for()`
calls, Python paired `if zh:` returns / `{"zh": ..., "en": ...}` / ternaries, Python docstrings,
and regex patterns).
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

RUST_CFG_NOT_TEST = re.compile(r"\bnot\s*\(\s*test\s*\)")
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
RUST_ITEM_KEYWORDS = frozenset(
    {
        "fn",
        "mod",
        "struct",
        "enum",
        "union",
        "trait",
        "impl",
        "type",
        "static",
        "use",
        "macro_rules",
    }
)
RUST_MODIFIER_KEYWORDS = frozenset({"default", "async", "unsafe", "extern"})
PY_RE_FUNCS = frozenset(
    {"compile", "match", "search", "fullmatch", "sub", "subn", "findall", "finditer", "split"}
)
PY_REGEX_NAME_RE = re.compile(r"(?:^|_)(?:re|regex|pattern|patterns|rx)$", re.I)
PY_ZH_NAMES = frozenset({"zh", "is_zh"})
PY_LANG_NAMES = frozenset({"lang", "language", "locale"})
CJK_EXCLUDED_FILES = frozenset(
    {
        "apps/tray/src/rules/roles.rs",
        "apps/tray/src/voice/live.rs",  # #[cfg(test)]-only cloud acceptance tests
        "src/agentnave/wait_task_status.py",
        "src/agentnave/dispatch_prompt.py",
        "src/agentnave/orchestration_rules.json",
    }
)

RustToken = tuple[str, str, int, int]


def _git(root: Path, *args: str) -> str | None:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout if result.returncode == 0 else None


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


def _tokenize_rust(source: str) -> list[RustToken]:
    tokens: list[RustToken] = []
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


def _is_punct(tok: RustToken, value: str) -> bool:
    return tok[0] == "PUNCT" and tok[1] == value


def _is_rust_item_start(tokens: list[RustToken], idx: int) -> bool:
    total = len(tokens)
    k = idx
    if k < total and tokens[k][0] == "IDENT" and tokens[k][1] == "pub":
        k += 1
        if k < total and _is_punct(tokens[k], "("):
            depth = 0
            while k < total:
                if tokens[k][0] == "PUNCT":
                    depth += (tokens[k][1] == "(") - (tokens[k][1] == ")")
                    if depth == 0:
                        k += 1
                        break
                k += 1
    while k < total and tokens[k][0] == "IDENT":
        word = tokens[k][1]
        if word == "const":
            return True
        if word in RUST_MODIFIER_KEYWORDS:
            k += 1
            if word == "extern" and k < total and tokens[k][0] == "STRING":
                k += 1
            continue
        break
    return k < total and tokens[k][0] == "IDENT" and tokens[k][1] in RUST_ITEM_KEYWORDS


def _rust_test_token_indices(tokens: list[RustToken]) -> set[int]:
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
        is_item = _is_rust_item_start(tokens, j)
        nest = 0
        while j < total:
            tok = tokens[j]
            if tok[0] == "PUNCT":
                ch = tok[1]
                if nest == 0 and (ch in ("{", ";", "}") or (ch == "," and not is_item)):
                    break
                if ch in ("(", "[", "{"):
                    nest += 1
                elif ch in (")", "]", "}") and nest > 0:
                    nest -= 1
            j += 1
        if j < total and _is_punct(tokens[j], "}"):
            in_test.update(range(i, j))
            i = j
            continue
        end = j
        if end < total and _is_punct(tokens[end], "{"):
            depth = 0
            while end < total:
                if tokens[end][0] == "PUNCT":
                    depth += (tokens[end][1] == "{") - (tokens[end][1] == "}")
                    if depth == 0:
                        break
                end += 1
        in_test.update(range(i, min(end + 1, total)))
        i = end + 1
    return in_test


def _rust_bilingual_token_indices(tokens: list[RustToken]) -> set[int]:
    allowed: set[int] = set()
    total = len(tokens)
    for i, (kind, text, _, _) in enumerate(tokens):
        if (
            kind != "IDENT"
            or text not in ("text", "text_for")
            or i + 1 >= total
            or not _is_punct(tokens[i + 1], "(")
        ):
            continue
        args: list[tuple[int, int]] = []
        depth, arg_start, j = 1, i + 2, i + 2
        while j < total and depth > 0:
            if tokens[j][0] == "PUNCT":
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


def _is_zh_condition(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id in PY_ZH_NAMES
    return bool(
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and len(test.comparators) == 1
        and isinstance(test.left, ast.Name)
        and test.left.id in PY_LANG_NAMES
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "zh"
    )


def _collect_str_constants(
    expr: ast.expr, env: dict[str, list[ast.expr]], seen: frozenset[str] = frozenset()
) -> list[ast.Constant]:
    out: list[ast.Constant] = []
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        out.append(expr)
    elif isinstance(expr, ast.Name) and expr.id in env and expr.id not in seen:
        next_seen = seen | {expr.id}
        for rhs in env[expr.id]:
            out.extend(_collect_str_constants(rhs, env, next_seen))
    elif isinstance(expr, ast.JoinedStr):
        for part in expr.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                out.append(part)
            elif (
                isinstance(part, ast.FormattedValue)
                and isinstance(part.value, ast.Name)
                and part.value.id in env
            ):
                out.extend(_collect_str_constants(part.value, env, seen))
    elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        out.extend(_collect_str_constants(expr.left, env, seen))
        out.extend(_collect_str_constants(expr.right, env, seen))
    elif isinstance(expr, ast.IfExp):
        out.extend(_collect_str_constants(expr.body, env, seen))
        out.extend(_collect_str_constants(expr.orelse, env, seen))
    elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
        if expr.func.attr == "format":
            out.extend(_collect_str_constants(expr.func.value, env, seen))
        elif (
            expr.func.attr == "join"
            and expr.args
            and isinstance(expr.args[0], ast.List | ast.Tuple)
        ):
            out.extend(_collect_str_constants(expr.func.value, env, seen))
            for elt in expr.args[0].elts:
                out.extend(_collect_str_constants(elt, env, seen))
    return out


def _has_cjk_in_expr(expr: ast.expr, env: dict[str, list[ast.expr]]) -> bool:
    return any(
        isinstance(c.value, str) and CJK_RE.search(c.value)
        for c in _collect_str_constants(expr, env)
    )


def _is_valid_english_expr(expr: ast.expr, env: dict[str, list[ast.expr]]) -> bool:
    for node in ast.walk(expr):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and CJK_RE.search(node.value)
        ):
            return False
    consts = _collect_str_constants(expr, env)
    if not consts:
        return False
    if any(isinstance(c.value, str) and CJK_RE.search(c.value) for c in consts):
        return False
    return any(isinstance(c.value, str) and ASCII_LETTER_RE.search(c.value) for c in consts)


def _stmts_always_return(stmts: list[ast.stmt]) -> bool:
    for stmt in stmts:
        if isinstance(stmt, ast.Return):
            return True
        if (
            isinstance(stmt, ast.If)
            and stmt.orelse
            and _stmts_always_return(stmt.body)
            and _stmts_always_return(stmt.orelse)
        ):
            return True
    return False


def _branch_env_and_returns(
    stmts: list[ast.stmt],
) -> tuple[dict[str, list[ast.expr]], list[ast.Return]]:
    env: dict[str, list[ast.expr]] = {}
    returns: list[ast.Return] = []

    def visit(body: list[ast.stmt]) -> None:
        for stmt in body:
            if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                continue
            if isinstance(stmt, ast.Return):
                returns.append(stmt)
            elif isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        env.setdefault(tgt.id, []).append(stmt.value)
            elif (
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.value is not None
            ) or (
                isinstance(stmt, ast.AugAssign)
                and isinstance(stmt.target, ast.Name)
                and isinstance(stmt.op, ast.Add)
            ):
                env.setdefault(stmt.target.id, []).append(stmt.value)
            elif isinstance(stmt, ast.If):
                visit(stmt.body)
                visit(stmt.orelse)
            elif isinstance(stmt, ast.With | ast.AsyncWith | ast.For | ast.AsyncFor | ast.While):
                visit(stmt.body)
                if isinstance(stmt, ast.For | ast.AsyncFor | ast.While):
                    visit(stmt.orelse)
            elif isinstance(stmt, ast.Try):
                visit(stmt.body)
                for h in stmt.handlers:
                    visit(h.body)
                visit(stmt.orelse)
                visit(stmt.finalbody)

    visit(stmts)
    return env, returns


def _allow_paired_python_bilingual(tree: ast.AST, allowed: set[int]) -> None:
    def scan_block(stmts: list[ast.stmt]) -> None:
        for idx, stmt in enumerate(stmts):
            if isinstance(stmt, ast.If) and _is_zh_condition(stmt.test):
                en_stmts: list[ast.stmt] | None = None
                if stmt.orelse:
                    en_stmts = stmt.orelse
                elif _stmts_always_return(stmt.body) and idx + 1 < len(stmts):
                    en_stmts = stmts[idx + 1 :]
                if en_stmts:
                    zh_env, zh_returns = _branch_env_and_returns(stmt.body)
                    en_env, en_returns = _branch_env_and_returns(en_stmts)
                    if (
                        zh_returns
                        and len(en_returns) >= len(zh_returns)
                        and all(
                            r.value is not None and _is_valid_english_expr(r.value, en_env)
                            for r in en_returns
                        )
                        and any(
                            r.value is not None and _has_cjk_in_expr(r.value, zh_env)
                            for r in zh_returns
                        )
                    ):
                        for r in zh_returns:
                            if r.value is not None:
                                allowed.update(
                                    id(c) for c in _collect_str_constants(r.value, zh_env)
                                )
            for attr in ("body", "orelse", "finalbody"):
                sub = getattr(stmt, attr, None)
                if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                    scan_block(sub)
            if isinstance(stmt, ast.Try):
                for h in stmt.handlers:
                    scan_block(h.body)

    if isinstance(tree, ast.Module):
        scan_block(tree.body)

    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            pairs = {
                k.value: v
                for k, v in zip(node.keys, node.values, strict=True)
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            zh_val, en_val = pairs.get("zh"), pairs.get("en")
            if (
                zh_val is not None
                and en_val is not None
                and _has_cjk_in_expr(zh_val, {})
                and _is_valid_english_expr(en_val, {})
            ):
                allowed.update(id(c) for c in _collect_str_constants(zh_val, {}))
        elif (
            isinstance(node, ast.IfExp)
            and _is_zh_condition(node.test)
            and _has_cjk_in_expr(node.body, {})
            and _is_valid_english_expr(node.orelse, {})
        ):
            allowed.update(id(c) for c in _collect_str_constants(node.body, {}))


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

    _allow_paired_python_bilingual(tree, allowed)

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


def _only_ascii_fields_added(before: str, after: str) -> bool:
    """An unchanged JSON record can share a diff line with a new English field."""

    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    def unchanged(old: object, new: object) -> bool:
        if isinstance(old, list) and isinstance(new, list):
            return len(old) == len(new) and all(
                unchanged(a, b) for a, b in zip(old, new, strict=True)
            )
        if isinstance(old, dict) and isinstance(new, dict):
            return old.keys() <= new.keys() and all(
                unchanged(old[k], v)
                if k in old
                else k.isascii() and isinstance(v, str) and v.isascii()
                for k, v in new.items()
            )
        return type(old) is type(new) and old == new

    try:
        return unchanged(
            json.loads(before, object_pairs_hook=unique),
            json.loads(after, object_pairs_hook=unique),
        )
    except ValueError:
        return False


def check_cjk_diff(root: Path, base: str) -> list[str]:
    """Fail if diff from `base` adds bare CJK strings in `apps/tray/src/` or `src/agentnave/`."""
    merge_base = (_git(root, "merge-base", base, "HEAD") or base).strip()
    diff_args = (
        "diff",
        "--unified=0",
        "--no-color",
        "--no-ext-diff",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "-M",
        "--diff-filter=AMR",
    )
    diff_text = _git(root, *diff_args, merge_base, "HEAD", "--", "apps/tray/src", "src/agentnave")
    if diff_text is None:
        return [f"CJK diff check failed: cannot diff against {base!r}"]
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
        if not (is_tray or is_srv):
            continue
        src = _git(root, "show", f"HEAD:{path}")
        if src is None:
            problems.append(f"{path}: CJK diff check failed: cannot read HEAD:{path}")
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
            if (
                bad
                and path.endswith(".json")
                and _only_ascii_fields_added(_git(root, "show", f"{merge_base}:{path}") or "", src)
            ):
                continue
            msg = (
                "bare CJK string added in src/agentnave/ "
                "(pair with English via if zh: return ... or {'zh': ..., 'en': ...})"
            )
        problems.extend(f"{path}:{ln}: {msg}" for ln in bad)
    return problems
