"""Read-only repository context and safe `docs/lessons.md` landing for general dreaming.

Resolves each dream session's `cwd` to its Git project via `resolve_project` (Git common dir,
never guessed by name), renders path-free deduplication context (`docs/lessons.md` with round
line numbers, `AGENTS.md`, `docs/adr/` titles), and lands validated `lesson` ops directly to
`<main worktree>/docs/lessons.md` without staging or committing.

Constraints
-----------
- Prompts and run records never expose absolute repository paths.
- Symlinks/junctions on `docs` or `docs/lessons.md` (or read-only reference files) are refused.
- Before writing, the file is compared against this round's snapshot; concurrent edits abort
  the write with an audit note and are never queued for retry.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from agentnave.bot_projects import ProjectScope, resolve_project
from agentnave.bots import resolve_within_dir
from agentnave.dream_ledger import DEFAULT_DREAM_LANG, DreamLang, is_english
from agentnave.memory_md import join_preserving_eol

REPO_PAGE_PREFIX = "repo:"
LESSONS_REL_PATH = "docs/lessons.md"
MAX_REPO_LESSONS_BYTES = 1024 * 1024
_MAX_REF_FILE_BYTES = 256 * 1024
_MAX_ADR_HEAD_BYTES = 4096
MAX_LESSON_TEXT_CHARS = 500
MAX_REPO_LINE_CHARS = 1_000
MAX_REPO_LESSONS_CHARS = 8_000
MAX_REPO_AGENTS_CHARS = 4_000
MAX_REPO_ADR_TITLES_CHARS = 3_000
MAX_REPO_CONTEXT_CHARS = 16_000

LESSONS_HEADER = (
    "# 项目踩坑经验\n\n"
    "只记本项目踩过的坑（现象、原因、避免方法、适用范围、日期与出处）；"
    "必须遵守的规则进 `AGENTS.md`，设计取舍进 ADR；已被测试、CI 或公共代码兜住或已失效的条目删掉。\n"
)
LESSONS_HEADER_EN = (
    "# Project lessons learned\n\n"
    "Record only real pitfalls encountered in this project (symptom, cause, how to avoid, scope, date, and source); "
    "mandatory rules belong in `AGENTS.md`, design trade-offs in ADRs; remove entries already guarded by tests, CI, or shared code, or no longer relevant.\n"
)

_PROMPT_TAG = re.compile(
    r"<(/?\s*(?:memory|sessions|global_rules|dream_skill|repo_projects)\b)",
    re.IGNORECASE,
)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
MAX_LESSON_SOURCES = 3
_SOURCE_SUFFIX = re.compile(
    r"\s*(?:（出处：[^（）\n]*）|\(source:\s*[^()\n]*\))\s*$", re.IGNORECASE
)
# A PR is named as `#683`, `PR 683` / `PR #683` or a `…/pull/683` URL, in a source and in text alike.
_PR_SOURCE = re.compile(
    r"(?:PR\s*#?\s*|#)(\d{1,7})|https?://\S+?/pull/(\d{1,7})(?:/\S*)?", re.IGNORECASE
)
_PR_IN_TEXT = re.compile(
    r"(?<![A-Za-z0-9_#&])(?:PR\s*#?\s*|#)(\d{1,7})(?!\d)|/pull/(\d{1,7})(?!\d)", re.IGNORECASE
)
# A branch must contain `/` (`fix/x`, `t3/x`) and is matched as a whole token, never a substring.
_BRANCH_SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)+")
# Boundaries are ASCII: Chinese written right against a name (`看#683`, `分支t3/x修复`) still counts.
_BRANCH_IN_TEXT = re.compile(
    r"(?<![A-Za-z0-9_./:-])[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)+"
)
_ADR_HEADING = re.compile(r"^\s*#\s+(.+?)\s*$")


@dataclass(frozen=True, slots=True)
class RepoProject:
    """One resolved Git repository participating in a dream batch."""

    alias: str
    key: str
    name: str
    root: Path
    page_id: str
    sessions: tuple[str, ...]
    identity: str = ""
    root_stat: tuple[int, int] | None = None


def is_repo_page(page: object) -> bool:
    """Whether an audit `page` identifier refers to a repository `docs/lessons.md`."""
    return isinstance(page, str) and page.startswith(REPO_PAGE_PREFIX)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _escape_prompt_tags(text: str) -> str:
    return _PROMPT_TAG.sub(r"&lt;\1", text)


def _closing_fence(text: str) -> str | None:
    open_fence: str | None = None
    for line in text.splitlines():
        if open_fence is None:
            if match := _FENCE.match(line):
                open_fence = match.group(1)
            continue
        close = line.strip()
        if close and set(close) == {open_fence[0]} and len(close) >= len(open_fence):
            open_fence = None
    return open_fence


def _truncate_text(text: str, limit: int, note: str) -> str:
    if len(text) <= limit:
        if fence := _closing_fence(text):
            return f"{text}\n{fence}"
        return text
    budget = max(0, limit - len(note) - 8)
    cut = text[:budget]
    if "\n" in cut:
        cut = cut.rsplit("\n", 1)[0]
    cut = cut.rstrip()
    if fence := _closing_fence(cut):
        cut = f"{cut}\n{fence}"
    return f"{cut}\n{note}" if cut else note


def resolve_batch_projects(
    session_cwds: Sequence[tuple[str, str | None]],
    cache: dict[str, ProjectScope | None],
) -> tuple[dict[str, RepoProject], dict[str, str]]:
    """Resolve session cwds to batch-local `RepoProject` aliases (`R1`, `R2`, ...).

    Returns `(projects_by_alias, session_alias_to_project_alias)`.
    Sessions without a resolvable Git repository are omitted.
    """
    order: list[str] = []
    scopes: dict[str, ProjectScope] = {}
    by_key_sessions: dict[str, list[str]] = {}
    for session_alias, cwd in session_cwds:
        if not isinstance(cwd, str) or not cwd.strip():
            continue
        if cwd not in cache:
            cache[cwd] = resolve_project(cwd)
        scope = cache[cwd]
        if scope is None:
            continue
        if scope.key not in scopes:
            order.append(scope.key)
            scopes[scope.key] = scope
            by_key_sessions[scope.key] = []
        by_key_sessions[scope.key].append(session_alias)

    raw_names = {key: (Path(scopes[key].root).name or key) for key in order}
    name_counts: dict[str, int] = {}
    for name in raw_names.values():
        name_counts[name] = name_counts.get(name, 0) + 1

    projects: dict[str, RepoProject] = {}
    session_to_project: dict[str, str] = {}
    for idx, key in enumerate(order, start=1):
        alias = f"R{idx}"
        scope = scopes[key]
        name = raw_names[key]
        label = f"{name}-{key[2:8]}" if name_counts[name] > 1 else name
        page_id = f"{REPO_PAGE_PREFIX}{label}/{LESSONS_REL_PATH}"
        sessions = tuple(by_key_sessions[key])
        root_path = Path(scope.root)
        root_stat: tuple[int, int] | None = None
        with suppress(OSError):
            st = root_path.lstat()
            if st.st_ino != 0:
                root_stat = (st.st_dev, st.st_ino)
        projects[alias] = RepoProject(
            alias=alias,
            key=key,
            name=name,
            root=root_path,
            page_id=page_id,
            sessions=sessions,
            identity=scope.identity,
            root_stat=root_stat,
        )
        for sess in sessions:
            session_to_project[sess] = alias
    return projects, session_to_project


def repo_lessons_symlink_error(root: Path, *, lang: DreamLang = DEFAULT_DREAM_LANG) -> str | None:
    """Return an error message if `docs` or `docs/lessons.md` is a symlink or unsafe path."""
    if not root.is_dir():
        return {
            "zh": "仓库主工作目录不存在，已拒绝写入",
            "en": "Repository main working directory does not exist; write rejected",
        }[lang]
    docs_dir = root / "docs"
    if _is_link(docs_dir):
        return {
            "zh": "仓库 docs 目录是符号链接，已拒绝写入",
            "en": "Repository docs directory is a symlink; write rejected",
        }[lang]
    if docs_dir.exists() and not docs_dir.is_dir():
        return {
            "zh": "仓库 docs 不是目录，已拒绝写入",
            "en": "Repository docs is not a directory; write rejected",
        }[lang]
    lessons_path = docs_dir / "lessons.md"
    if _is_link(lessons_path):
        return {
            "zh": "仓库 docs/lessons.md 是符号链接，已拒绝写入",
            "en": "Repository docs/lessons.md is a symlink; write rejected",
        }[lang]
    try:
        resolve_within_dir(root, "docs", "lessons.md")
    except ValueError:
        return {
            "zh": "仓库 docs/lessons.md 路径越界，已拒绝写入",
            "en": "Repository docs/lessons.md escapes repository root; write rejected",
        }[lang]
    if lessons_path.exists():
        try:
            info = lessons_path.lstat()
        except OSError:
            return {
                "zh": "仓库 docs/lessons.md 无法读取，已拒绝写入",
                "en": "Repository docs/lessons.md could not be read; write rejected",
            }[lang]
        if not stat.S_ISREG(info.st_mode):
            return {
                "zh": "仓库 docs/lessons.md 不是普通文件，已拒绝写入",
                "en": "Repository docs/lessons.md is not a regular file; write rejected",
            }[lang]
    return None


def read_repo_lessons(
    root: Path, *, lang: DreamLang = DEFAULT_DREAM_LANG
) -> tuple[str | None, str | None]:
    """Read `<root>/docs/lessons.md` safely.

    Returns `(text_or_none, error_or_none)`. When the file does not exist yet and paths are safe,
    returns `(None, None)`.
    """
    if (err := repo_lessons_symlink_error(root, lang=lang)) is not None:
        return None, err
    lessons_path = root / "docs" / "lessons.md"
    try:
        info = lessons_path.lstat()
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, {
            "zh": "仓库 docs/lessons.md 无法读取",
            "en": "Repository docs/lessons.md could not be read",
        }[lang]
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_REPO_LESSONS_BYTES:
        return None, {
            "zh": "仓库 docs/lessons.md 不是普通文件或超过 1 MiB 上限",
            "en": "Repository docs/lessons.md is not a regular file or exceeds the 1 MiB limit",
        }[lang]
    try:
        return lessons_path.read_bytes().decode("utf-8"), None
    except (OSError, UnicodeDecodeError):
        return None, {
            "zh": "仓库 docs/lessons.md 无法按 UTF-8 读取",
            "en": "Repository docs/lessons.md could not be decoded as UTF-8",
        }[lang]


def _read_safe_ref_file(
    root: Path, *parts: str, max_bytes: int = _MAX_REF_FILE_BYTES
) -> str | None:
    cur = root
    for part in parts:
        cur = cur / part
        if _is_link(cur):
            return None
    try:
        info = cur.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
        return None
    try:
        return cur.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _read_adr_titles(root: Path) -> list[str]:
    docs_dir = root / "docs"
    if _is_link(docs_dir) or not docs_dir.is_dir():
        return []
    adr_dir = docs_dir / "adr"
    if _is_link(adr_dir) or not adr_dir.is_dir():
        return []
    try:
        entries = sorted(adr_dir.iterdir())
    except OSError:
        return []
    titles: list[str] = []
    for entry in entries:
        if (
            not entry.name.endswith(".md")
            or entry.name.lower() == "readme.md"
            or entry.name.startswith(".")
            or _is_link(entry)
        ):
            continue
        try:
            info = entry.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            with entry.open("rb") as stream:
                head = stream.read(_MAX_ADR_HEAD_BYTES).decode("utf-8", errors="ignore")
        except OSError:
            continue
        title = ""
        for line in head.splitlines():
            if match := _ADR_HEADING.match(line):
                title = match.group(1).strip()
                break
        safe_entry_name = _escape_prompt_tags(entry.name)
        if title:
            entry_line = f"- {safe_entry_name}: {_escape_prompt_tags(title)}"
        else:
            entry_line = f"- {safe_entry_name}"
        if len(entry_line) > MAX_REPO_LINE_CHARS:
            entry_line = entry_line[: MAX_REPO_LINE_CHARS - 1] + "…"
        titles.append(entry_line)
    return titles


def _cap_single_line(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return (text[: max(0, limit - 1)] + "…") if limit > 0 else ""


def _render_numbered_lessons(
    alias: str, text: str | None, limit: int, *, lang: DreamLang = DEFAULT_DREAM_LANG
) -> str:
    if text is None:
        return {
            "zh": "（尚未创建 `docs/lessons.md`；如有需要补记的踩坑经验，用 add 新建）",
            "en": (
                "(`docs/lessons.md` does not exist yet; use add to create it if there is a lesson to record.)"
            ),
        }[lang]
    raw_lines = text.splitlines()
    if not raw_lines:
        return {
            "zh": "（`docs/lessons.md` 当前为空）",
            "en": "(`docs/lessons.md` is currently empty.)",
        }[lang]
    note_tpl = {
        "zh": "（docs/lessons.md 较长，仅展示前 {} 行，其余未展示）",
        "en": (
            "(docs/lessons.md is long; showing only the first {} lines, remaining lines omitted.)"
        ),
    }[lang]
    note_reserve = len(note_tpl.format(len(raw_lines))) + 1
    rendered: list[str] = []
    used = 0
    truncated = False
    for num, line in enumerate(raw_lines, start=1):
        prefix = f"{alias}:L{num}  "
        safe_line = _escape_prompt_tags(line)
        row = _cap_single_line(f"{prefix}{safe_line}", MAX_REPO_LINE_CHARS)
        sep = 1 if rendered else 0
        need_reserve = note_reserve if num < len(raw_lines) else 0
        if used + sep + len(row) + need_reserve > limit:
            if not rendered:
                note_one = note_tpl.format(1)
                avail = limit - len(note_one) - 1
                if avail > len(prefix) + 1:
                    rendered.append(_cap_single_line(row, avail))
            truncated = True
            break
        rendered.append(row)
        used += sep + len(row)
    body = "\n".join(rendered)
    if truncated:
        note = note_tpl.format(len(rendered))
        body = f"{body}\n{note}" if body else note[: max(0, limit)]
    return body


def render_repo_projects_section(
    projects: Mapping[str, RepoProject],
    snapshots: Mapping[str, str | None],
    *,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> tuple[str, list[str]]:
    """Render path-free read-only project dedup context for `<repo_projects>`.

    Returns `(rendered_text, included_aliases)`. Projects omitted due to the total budget
    are excluded from `included_aliases` so callers remove them from the writable batch map.
    """
    if not projects:
        return "", []
    omit_note = {
        "zh": "（其余项目上下文超出总长度上限，已省略）",
        "en": "(Remaining project contexts exceeded the total length limit and were omitted.)",
    }[lang]
    items = list(projects.items())
    count = len(items)
    total_reserve = (len(omit_note) + 2) if count > 1 else 0
    max_single = max(0, MAX_REPO_CONTEXT_CHARS - total_reserve)
    per_repo_budget = min(max_single, max(2_000, MAX_REPO_CONTEXT_CHARS // count))
    blocks: list[str] = []
    included: list[str] = []
    total = 0
    for idx, (alias, repo) in enumerate(items):
        lessons_limit = min(MAX_REPO_LESSONS_CHARS, per_repo_budget // 2)
        agents_limit = min(MAX_REPO_AGENTS_CHARS, per_repo_budget // 3)
        adr_limit = min(MAX_REPO_ADR_TITLES_CHARS, per_repo_budget // 4)

        safe_name = _escape_prompt_tags(repo.name)
        lines = [
            (
                {
                    "zh": f"### {alias}：{safe_name}（所属会话：{', '.join(repo.sessions)}）",
                    "en": f"### {alias}: {safe_name} (sessions: {', '.join(repo.sessions)})",
                }[lang]
            ),
            (
                {
                    "zh": "#### 现有 docs/lessons.md（行号仅本轮有效）",
                    "en": (
                        "#### Existing docs/lessons.md (line numbers valid for this round only)"
                    ),
                }[lang]
            ),
            _render_numbered_lessons(alias, snapshots.get(repo.key), lessons_limit, lang=lang),
        ]
        agents_raw = _read_safe_ref_file(repo.root, "AGENTS.md")
        if agents_raw and agents_raw.strip():
            agents_clean = _truncate_text(
                _escape_prompt_tags(agents_raw.strip()),
                agents_limit,
                (
                    {
                        "zh": "（AGENTS.md 较长，已按上限截断，其余未展示）",
                        "en": (
                            "(AGENTS.md was long and truncated to the limit; remaining content omitted.)"
                        ),
                    }[lang]
                ),
            )
            lines += [
                {
                    "zh": "#### 现有 AGENTS.md（只读查重）",
                    "en": "#### Existing AGENTS.md (read-only dedup)",
                }[lang],
                agents_clean,
            ]
        adr_titles = _read_adr_titles(repo.root)
        if adr_titles:
            adr_text = _truncate_text(
                "\n".join(adr_titles),
                adr_limit,
                (
                    {
                        "zh": "（ADR 标题列表较长，已按上限截断，其余未展示）",
                        "en": (
                            "(ADR title list was long and truncated to the limit; remaining titles omitted.)"
                        ),
                    }[lang]
                ),
            )
            lines += [
                {
                    "zh": "#### 现有 docs/adr/ 标题（只读查重）",
                    "en": "#### Existing docs/adr/ titles (read-only dedup)",
                }[lang],
                adr_text,
            ]
        block = "\n".join(lines)
        if len(block) > per_repo_budget:
            block = _truncate_text(
                block,
                per_repo_budget,
                (
                    {
                        "zh": "（该项目上下文已按单仓库上限截断，其余未展示）",
                        "en": (
                            "(Project context truncated to the per-repository limit; remaining content omitted.)"
                        ),
                    }[lang]
                ),
            )
            if len(block) > per_repo_budget:
                block = block[:per_repo_budget]
        sep = 2 if blocks else 0
        has_more = idx + 1 < count
        reserve = (len(omit_note) + 2) if has_more else 0
        if not block or total + sep + len(block) + reserve > MAX_REPO_CONTEXT_CHARS:
            if blocks:
                blocks.append(omit_note)
            break
        blocks.append(block)
        included.append(alias)
        total += sep + len(block)
    return "\n\n".join(blocks), included


def strip_lesson_source(body: str) -> str:
    """Lesson body without its trailing `（出处：…）`, so dedupe ignores where it came from."""
    return _SOURCE_SUFFIX.sub("", body).strip()


def _seen_sources(texts: Sequence[str]) -> tuple[set[str], set[str]]:
    """PR numbers and branch-like tokens (with `/`) that the given message bodies show."""
    prs: set[str] = set()
    branches: set[str] = set()
    for text in texts:
        prs.update(m.group(1) or m.group(2) for m in _PR_IN_TEXT.finditer(text))
        branches.update(m.group(0).rstrip(".") for m in _BRANCH_IN_TEXT.finditer(text))
    return prs, branches


def lesson_sources(
    raw: object, texts: Sequence[str], *, lang: DreamLang = DEFAULT_DREAM_LANG
) -> tuple[list[str] | None, str | None]:
    """Normalize a lesson's `sources` (PR numbers or branch names) and require each one to be
    shown by `texts`: the project's message bodies (never the service's own labels), plus the
    old line on replace.

    Returns `(labels, None)` such as `["PR #677", "分支 t3/fix-x"]`, or `(None, problem)`.
    """
    items = cast(list[object], raw) if isinstance(raw, list) else []
    values = [item.strip() for item in items if isinstance(item, str) and item.strip()]
    if not values or len(values) != len(items) or len(values) > MAX_LESSON_SOURCES:
        return None, (
            {
                "zh": f"lesson 需要 1～{MAX_LESSON_SOURCES} 个出处（PR 号或分支名）",
                "en": (
                    f"Lesson requires 1-{MAX_LESSON_SOURCES} sources (PR number or branch name)"
                ),
            }[lang]
        )
    prs, branches = _seen_sources(texts)
    labels: list[str] = []
    for value in values:
        if pr := _PR_SOURCE.fullmatch(value):
            number = pr.group(1) or pr.group(2)
            found, label = number in prs, f"PR #{number}"
        elif _BRANCH_SOURCE.fullmatch(value) and len(value) <= 100:
            found, label = (
                value in branches,
                ({"zh": f"分支 {value}", "en": f"branch {value}"}[lang]),
            )
        else:
            return None, (
                {
                    "zh": f"出处只能是 PR 号或含 / 的分支名：{value[:40]}",
                    "en": (
                        f"Source must be a PR number or a branch name containing /: {value[:40]}"
                    ),
                }[lang]
            )
        if not found:
            return None, (
                {
                    "zh": f"出处在该项目的会话里找不到：{value[:40]}",
                    "en": f"Source not found in this project's sessions: {value[:40]}",
                }[lang]
            )
        if label not in labels:
            labels.append(label)
    return labels, None


def format_lesson_line(
    body: str, sources: Sequence[str], day: str, *, lang: DreamLang = DEFAULT_DREAM_LANG
) -> str:
    """`- 正文（出处：PR #677） [YYYY-MM-DD]` or `- body (source: PR #677) [YYYY-MM-DD]`."""
    if is_english(lang):
        return f"- {body} (source: {', '.join(sources)}) [{day}]"
    return f"- {body}（出处：{'、'.join(sources)}） [{day}]"


def is_replaceable_lesson_line(lines: Sequence[str], line_no: int) -> bool:
    """Whether 1-based `line_no` is a top-level `- ` bullet outside fenced code blocks."""
    if not 1 <= line_no <= len(lines):
        return False
    open_fence: str | None = None
    for idx, line in enumerate(lines, start=1):
        if open_fence is None:
            if match := _FENCE.match(line):
                open_fence = match.group(1)
                if idx == line_no:
                    return False
                continue
            if idx == line_no:
                return line.startswith("- ")
        else:
            if idx == line_no:
                return False
            close = line.strip()
            if close and set(close) == {open_fence[0]} and len(close) >= len(open_fence):
                open_fence = None
    return False


def apply_lesson_ops(
    before: str | None,
    ops: Sequence[tuple[str, int | None, str]],
    *,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> tuple[str, list[str], list[str]]:
    """Apply validated lesson `(action, line_no, new_line)` ops to `docs/lessons.md`,
    preserving existing line endings (CRLF/LF) and trailing newline presence."""
    added: list[str] = []
    removed: list[str] = []
    if before is None:
        for action, _line_no, new_line in ops:
            if action == "add":
                added.append(new_line)
        header = LESSONS_HEADER_EN if is_english(lang) else LESSONS_HEADER
        after = header + "\n" + "\n".join(added) + "\n"
        return after, added, removed

    lines = before.splitlines()
    for action, line_no, new_line in sorted(
        (item for item in ops if item[1] is not None),
        key=lambda item: -(item[1] or 0),
    ):
        if action == "replace" and line_no is not None:
            idx = line_no - 1
            removed.append(lines[idx])
            lines[idx] = new_line
            added.append(new_line)
    for action, _line_no, new_line in ops:
        if action == "add":
            lines.append(new_line)
            added.append(new_line)
    return join_preserving_eol(lines, before), added, removed


def _verify_repo_identity(
    root: Path,
    expected_key: str | None,
    expected_identity: str | None,
    expected_root_stat: tuple[int, int] | None = None,
    *,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> str | None:
    if expected_key is None and expected_identity is None and expected_root_stat is None:
        return None
    if expected_root_stat is not None:
        try:
            st = root.lstat()
        except OSError:
            return {
                "zh": "仓库主工作目录已不存在，已放弃写入",
                "en": "Repository main working directory no longer exists; write aborted",
            }[lang]
        if st.st_ino != 0 and (st.st_dev, st.st_ino) != expected_root_stat:
            return {
                "zh": "仓库身份在整理期间发生变化，已放弃写入",
                "en": "Repository identity changed during dreaming; write aborted",
            }[lang]
    live = resolve_project(root)
    if live is None:
        return {
            "zh": "仓库主工作目录已不再是有效 Git 仓库，已放弃写入",
            "en": (
                "Repository main working directory is no longer a valid Git repository; write aborted"
            ),
        }[lang]
    if expected_key is not None and live.key != expected_key:
        return {
            "zh": "仓库身份在整理期间发生变化，已放弃写入",
            "en": "Repository identity changed during dreaming; write aborted",
        }[lang]
    if expected_identity is not None and live.identity != expected_identity:
        return {
            "zh": "仓库身份在整理期间发生变化，已放弃写入",
            "en": "Repository identity changed during dreaming; write aborted",
        }[lang]
    try:
        if Path(live.root).resolve() != root.resolve():
            return {
                "zh": "仓库主工作目录在整理期间发生变化，已放弃写入",
                "en": "Repository main working directory changed during dreaming; write aborted",
            }[lang]
    except OSError:
        return {
            "zh": "仓库主工作目录无法解析，已放弃写入",
            "en": "Repository main working directory could not be resolved; write aborted",
        }[lang]
    return None


def _os_error_label(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def write_repo_lessons(
    root: Path,
    expected_snapshot: str | None,
    ops: Sequence[tuple[str, int | None, str]],
    *,
    expected_key: str | None = None,
    expected_identity: str | None = None,
    expected_root_stat: tuple[int, int] | None = None,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> tuple[str | None, list[str], list[str], str | None]:
    """Re-verify repository identity, compare snapshot, verify symlink safety, and safely
    write `<root>/docs/lessons.md` without staging or committing.

    - When creating a new file, uses exclusive creation (`O_CREAT | O_EXCL`) so a concurrently
      created file is never overwritten.
    - When updating an existing file, preserves original permissions, re-reads the target right
      before the final atomic `os.replace`, and aborts on any concurrent modification.
    - Isolates all `OSError` failures as a readable reject reason and removes an empty `docs/`
      directory if this call created it.
    """
    if (
        id_err := _verify_repo_identity(
            root, expected_key, expected_identity, expected_root_stat, lang=lang
        )
    ) is not None:
        return None, [], [], id_err
    current, read_err = read_repo_lessons(root, lang=lang)
    if read_err is not None:
        return None, [], [], read_err
    if current != expected_snapshot:
        return (
            None,
            [],
            [],
            {
                "zh": "仓库 docs/lessons.md 在整理期间被修改，已放弃写入",
                "en": "Repository docs/lessons.md was modified during dreaming; write aborted",
            }[lang],
        )
    lessons_path = root / "docs" / "lessons.md"
    orig_mode: int | None = None
    if expected_snapshot is not None:
        try:
            orig_mode = stat.S_IMODE(lessons_path.lstat().st_mode)
        except OSError as exc:
            return (
                None,
                [],
                [],
                {
                    "zh": f"无法读取仓库 docs/lessons.md 权限：{_os_error_label(exc)}",
                    "en": (
                        f"Failed to read repository docs/lessons.md permissions: {_os_error_label(exc)}"
                    ),
                }[lang],
            )
    after, added, removed = apply_lesson_ops(current, ops, lang=lang)
    encoded = after.encode("utf-8")
    if len(encoded) > MAX_REPO_LESSONS_BYTES:
        return (
            None,
            [],
            [],
            {
                "zh": "写入后将超过 docs/lessons.md 1 MiB 上限",
                "en": "Writing would exceed the 1 MiB limit for docs/lessons.md",
            }[lang],
        )
    docs_dir = root / "docs"
    created_docs_dir = False
    if not docs_dir.exists():
        try:
            docs_dir.mkdir()
            created_docs_dir = True
        except FileExistsError:
            pass
        except OSError as exc:
            return (
                None,
                [],
                [],
                {
                    "zh": f"无法创建仓库 docs 目录：{_os_error_label(exc)}",
                    "en": f"Failed to create repository docs directory: {_os_error_label(exc)}",
                }[lang],
            )

    def _cleanup_docs_dir() -> None:
        if created_docs_dir:
            with suppress(OSError):
                docs_dir.rmdir()

    if (err := repo_lessons_symlink_error(root, lang=lang)) is not None:
        _cleanup_docs_dir()
        return None, [], [], err
    if (
        id_err := _verify_repo_identity(
            root, expected_key, expected_identity, expected_root_stat, lang=lang
        )
    ) is not None:
        _cleanup_docs_dir()
        return None, [], [], id_err

    if expected_snapshot is None:
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
        )
        created_file = False
        try:
            fd = os.open(lessons_path, flags, 0o666)
            created_file = True
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
        except FileExistsError:
            _cleanup_docs_dir()
            return (
                None,
                [],
                [],
                {
                    "zh": "仓库 docs/lessons.md 在整理期间被修改，已放弃写入",
                    "en": (
                        "Repository docs/lessons.md was modified during dreaming; write aborted"
                    ),
                }[lang],
            )
        except OSError as exc:
            if created_file:
                with suppress(OSError):
                    lessons_path.unlink(missing_ok=True)
            _cleanup_docs_dir()
            return (
                None,
                [],
                [],
                {
                    "zh": f"写入仓库 docs/lessons.md 失败：{_os_error_label(exc)}",
                    "en": f"Failed to write repository docs/lessons.md: {_os_error_label(exc)}",
                }[lang],
            )
        return after, added, removed, None

    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".lessons-", dir=docs_dir)
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
        if orig_mode is not None:
            os.chmod(tmp_name, orig_mode)
        if (
            id_err := _verify_repo_identity(
                root, expected_key, expected_identity, expected_root_stat, lang=lang
            )
        ) is not None:
            return None, [], [], id_err
        live, live_err = read_repo_lessons(root, lang=lang)
        if live_err is not None:
            return None, [], [], live_err
        if live != expected_snapshot:
            return (
                None,
                [],
                [],
                {
                    "zh": "仓库 docs/lessons.md 在整理期间被修改，已放弃写入",
                    "en": (
                        "Repository docs/lessons.md was modified during dreaming; write aborted"
                    ),
                }[lang],
            )
        os.replace(tmp_name, lessons_path)
        tmp_name = None
    except OSError as exc:
        return (
            None,
            [],
            [],
            {
                "zh": f"写入仓库 docs/lessons.md 失败：{_os_error_label(exc)}",
                "en": f"Failed to write repository docs/lessons.md: {_os_error_label(exc)}",
            }[lang],
        )
    finally:
        if tmp_name is not None:
            with suppress(OSError):
                Path(tmp_name).unlink(missing_ok=True)
    return after, added, removed, None
