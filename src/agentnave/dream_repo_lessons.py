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

import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agentnave.bot_projects import ProjectScope, resolve_project
from agentnave.bots import resolve_within_dir
from agentnave.dream_ledger import sanitize_audit_text
from agentnave.store import write_file

REPO_PAGE_PREFIX = "repo:"
LESSONS_REL_PATH = "docs/lessons.md"
MAX_REPO_LESSONS_BYTES = 1024 * 1024
_MAX_REF_FILE_BYTES = 256 * 1024
_MAX_ADR_HEAD_BYTES = 4096
MAX_LESSON_TEXT_CHARS = 500
MAX_REPO_LESSONS_CHARS = 8_000
MAX_REPO_AGENTS_CHARS = 4_000
MAX_REPO_ADR_TITLES_CHARS = 3_000
MAX_REPO_CONTEXT_CHARS = 16_000

LESSONS_HEADER = (
    "# 项目踩坑经验\n\n"
    "只记本项目踩过的坑（现象、原因、避免方法、适用范围）；"
    "必须遵守的规则进 `AGENTS.md`，设计取舍进 ADR。\n"
)

_PROMPT_TAG = re.compile(
    r"<(/?\s*(?:memory|sessions|global_rules|dream_skill|repo_projects)\b)",
    re.IGNORECASE,
)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_EXTRA_SECRET = re.compile(
    r"(?i:password|passwd|api[_-]?key|access[_-]?token|secret|密码|口令|验证码)\s*[:=：]\s*\S{4,}"
    r"|\bAKIA[0-9A-Z]{16}\b|\bxox[abprs]-[A-Za-z0-9-]{10,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
)
_HOME_PATH = re.compile(
    r"(?:(?<![A-Za-z0-9_.:/-])/(?:Users|home)/"
    r"|(?<![A-Za-z0-9])[A-Za-z]:[\\/]+(?:Users|Documents and Settings)[\\/]+)"
    r"(?:[^/\\\n\"'`<>|]{0,63}[^\s/\\\"'`<>|](?=[/\\])|[^\s/\\\"'`,;)>}\]]+)"
    r"[^\s\"'`,;)>}\]]*",
    re.IGNORECASE,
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


def is_repo_page(page: object) -> bool:
    """Whether an audit `page` identifier refers to a repository `docs/lessons.md`."""
    return isinstance(page, str) and page.startswith(REPO_PAGE_PREFIX)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _escape_prompt_tags(text: str) -> str:
    return _PROMPT_TAG.sub(r"&lt;\1", text)


def _sanitize_ref_text(text: str) -> str:
    cleaned = _HOME_PATH.sub("[local-path]", text)
    cleaned = sanitize_audit_text(cleaned)
    cleaned = _EXTRA_SECRET.sub("[redacted-secret]", cleaned)
    return _escape_prompt_tags(cleaned)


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
        projects[alias] = RepoProject(
            alias=alias,
            key=key,
            name=name,
            root=Path(scope.root),
            page_id=page_id,
            sessions=sessions,
        )
        for sess in sessions:
            session_to_project[sess] = alias
    return projects, session_to_project


def repo_lessons_symlink_error(root: Path) -> str | None:
    """Return an error message if `docs` or `docs/lessons.md` is a symlink or unsafe path."""
    if not root.is_dir():
        return "仓库主工作目录不存在，已拒绝写入"
    docs_dir = root / "docs"
    if _is_link(docs_dir):
        return "仓库 docs 目录是符号链接，已拒绝写入"
    if docs_dir.exists() and not docs_dir.is_dir():
        return "仓库 docs 不是目录，已拒绝写入"
    lessons_path = docs_dir / "lessons.md"
    if _is_link(lessons_path):
        return "仓库 docs/lessons.md 是符号链接，已拒绝写入"
    try:
        resolve_within_dir(root, "docs", "lessons.md")
    except ValueError:
        return "仓库 docs/lessons.md 路径越界，已拒绝写入"
    if lessons_path.exists():
        try:
            info = lessons_path.lstat()
        except OSError:
            return "仓库 docs/lessons.md 无法读取，已拒绝写入"
        if not stat.S_ISREG(info.st_mode):
            return "仓库 docs/lessons.md 不是普通文件，已拒绝写入"
    return None


def read_repo_lessons(root: Path) -> tuple[str | None, str | None]:
    """Read `<root>/docs/lessons.md` safely.

    Returns `(text_or_none, error_or_none)`. When the file does not exist yet and paths are safe,
    returns `(None, None)`.
    """
    if (err := repo_lessons_symlink_error(root)) is not None:
        return None, err
    lessons_path = root / "docs" / "lessons.md"
    try:
        info = lessons_path.lstat()
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, "仓库 docs/lessons.md 无法读取"
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_REPO_LESSONS_BYTES:
        return None, "仓库 docs/lessons.md 不是普通文件或超过 1 MiB 上限"
    try:
        return lessons_path.read_bytes().decode("utf-8"), None
    except (OSError, UnicodeDecodeError):
        return None, "仓库 docs/lessons.md 无法按 UTF-8 读取"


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
        if title:
            titles.append(f"- {entry.name}: {_sanitize_ref_text(title)}")
        else:
            titles.append(f"- {entry.name}")
    return titles


def _render_numbered_lessons(alias: str, text: str | None, limit: int) -> str:
    if text is None:
        return "（尚未创建 `docs/lessons.md`；如有需要补记的踩坑经验，用 add 新建）"
    raw_lines = text.splitlines()
    if not raw_lines:
        return "（`docs/lessons.md` 当前为空）"
    rendered: list[str] = []
    used = 0
    truncated = False
    for num, line in enumerate(raw_lines, start=1):
        row = _escape_prompt_tags(f"{alias}:L{num}  {line}")
        if rendered and used + len(row) + 1 > limit:
            truncated = True
            break
        rendered.append(row)
        used += len(row) + 1
    body = "\n".join(rendered)
    if truncated:
        body += f"\n（docs/lessons.md 较长，仅展示前 {len(rendered)} 行，其余未展示）"
    return body


def render_repo_projects_section(
    projects: Mapping[str, RepoProject],
    snapshots: Mapping[str, str | None],
) -> str:
    """Render path-free read-only project dedup context for `<repo_projects>`."""
    if not projects:
        return ""
    count = len(projects)
    per_repo_budget = max(2_000, MAX_REPO_CONTEXT_CHARS // count)
    blocks: list[str] = []
    total = 0
    for alias, repo in projects.items():
        lessons_limit = min(MAX_REPO_LESSONS_CHARS, per_repo_budget // 2)
        agents_limit = min(MAX_REPO_AGENTS_CHARS, per_repo_budget // 3)
        adr_limit = min(MAX_REPO_ADR_TITLES_CHARS, per_repo_budget // 4)

        safe_name = _escape_prompt_tags(repo.name)
        lines = [
            f"### {alias}：{safe_name}（所属会话：{', '.join(repo.sessions)}）",
            "#### 现有 docs/lessons.md（行号仅本轮有效）",
            _render_numbered_lessons(alias, snapshots.get(repo.key), lessons_limit),
        ]
        agents_raw = _read_safe_ref_file(repo.root, "AGENTS.md")
        if agents_raw and agents_raw.strip():
            agents_clean = _truncate_text(
                _sanitize_ref_text(agents_raw.strip()),
                agents_limit,
                "（AGENTS.md 较长，已按上限截断，其余未展示）",
            )
            lines += ["#### 现有 AGENTS.md（只读查重）", agents_clean]
        adr_titles = _read_adr_titles(repo.root)
        if adr_titles:
            adr_text = _truncate_text(
                "\n".join(adr_titles),
                adr_limit,
                "（ADR 标题列表较长，已按上限截断，其余未展示）",
            )
            lines += ["#### 现有 docs/adr/ 标题（只读查重）", adr_text]
        block = "\n".join(lines)
        if blocks and total + len(block) + 2 > MAX_REPO_CONTEXT_CHARS:
            blocks.append("（其余项目上下文超出总长度上限，已省略）")
            break
        blocks.append(block)
        total += len(block) + 2
    return "\n\n".join(blocks)


def apply_lesson_ops(
    before: str | None,
    ops: Sequence[tuple[str, int | None, str]],
) -> tuple[str, list[str], list[str]]:
    """Apply validated lesson `(action, line_no, new_line)` ops to `docs/lessons.md`."""
    added: list[str] = []
    removed: list[str] = []
    if before is None:
        for action, _line_no, new_line in ops:
            if action == "add":
                added.append(new_line)
        after = LESSONS_HEADER + "\n" + "\n".join(added) + "\n"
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
    return "\n".join(lines) + "\n", added, removed


def write_repo_lessons(
    root: Path,
    expected_snapshot: str | None,
    ops: Sequence[tuple[str, int | None, str]],
) -> tuple[str | None, list[str], list[str], str | None]:
    """Compare snapshot, verify symlink safety, and atomically write `<root>/docs/lessons.md`.

    Returns `(after_text, added, removed, reject_reason)`. Never stages or commits.
    """
    current, read_err = read_repo_lessons(root)
    if read_err is not None:
        return None, [], [], read_err
    if current != expected_snapshot:
        return None, [], [], "仓库 docs/lessons.md 在整理期间被修改，已放弃写入"
    after, added, removed = apply_lesson_ops(current, ops)
    encoded = after.encode("utf-8")
    if len(encoded) > MAX_REPO_LESSONS_BYTES:
        return None, [], [], "写入后将超过 docs/lessons.md 1 MiB 上限"
    docs_dir = root / "docs"
    if not docs_dir.exists():
        docs_dir.mkdir(exist_ok=True)
    if (err := repo_lessons_symlink_error(root)) is not None:
        return None, [], [], err
    write_file(docs_dir / "lessons.md", encoded)
    return after, added, removed, None
