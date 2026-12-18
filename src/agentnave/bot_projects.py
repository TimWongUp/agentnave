"""Project-scoped specialist experience under bots.json v3 (ADR-0153 记忆归属).

Layout inside a specialist home `<root>/<id>/`:

- `PERSONA.md`: the user's persona, loaded for every task.
- `methods.md`: reusable cross-project methods, the only experience a new project gets.
  Supports natural Markdown (`## <section>` and `- text [YYYY-MM-DD]`) as well as legacy
  lines (`- [YYYY-MM-DD] [m-xxxxxxxx] [from:<project>/<fact>,...] [evidence:<ref>] text`).
- `projects/<key>/PROJECT.json`: the verifiable Git common-dir identity behind `<key>`.
- `projects/<key>/logs/YYYY-MM.md`: work observations of that project only. Lines:
  `- [YYYY-MM-DD] [f-xxxxxxxx] [src:<source>] text`.
- `PROFILE.md` and `logs/`: legacy unscoped material and imports, kept for lookup only and never
  injected as general experience.

Every write runs under the specialist assets fence (bots-migration marker, current bots.json
root) and the home's directory lock, compares before replacing, and leaves memory history. The
read and write calls below are the protocol later consolidation (dreaming) builds on.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal, NotRequired, TypedDict, cast
from uuid import uuid4

from agentnave.bot_memory import (
    MemoryApplyResult,
    bot_assets_fence,
    bot_dir_lock,
    recall_text,
    record_bot_change,
    sanitize_memory_text,
)
from agentnave.bots import BotConfig, ensure_safe_memory_root, log_paths, resolve_within_dir
from agentnave.members import data_root as app_data_root
from agentnave.memory_md import strip_frontmatter
from agentnave.store import write_file
from agentnave.transport.sections import MemoryProposal

PROJECTS_DIR = "projects"
METHODS_FILE = "methods.md"
PROJECT_FILE = "PROJECT.json"
PROJECT_KEY = re.compile(r"p-[0-9a-f]{24}")
_SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,127}")
_OBSERVATION = re.compile(
    r"- \[(\d{4}-\d{2}-\d{2})\] \[(f-[0-9a-f]{8})\] \[src:([A-Za-z0-9:._-]+)\] (.+)"
)
_METHOD = re.compile(
    r"- \[(\d{4}-\d{2}-\d{2})\] \[(m-[0-9a-f]{8})\] \[from:([^\]\s]+)\] "
    r"\[evidence:([^\]\s]+)\] (.+)"
)
_TRAILING_DATE = re.compile(r"^(.*?)\s+\[(\d{4}-\d{2}-\d{2})\]$")
_METHOD_INDEX_LINE = re.compile(r"^\s*-\s+(methods/[a-z0-9][a-z0-9-]{0,63}\.md(?:\s+—|\s*$).*)")


@dataclass(frozen=True, slots=True)
class ProjectScope:
    """A project known by its Git common directory: every worktree of it shares the key."""

    key: str
    identity: str
    root: str


class Observation(TypedDict):
    date: str
    fact_id: str
    source: str
    text: str
    file: str


class Method(TypedDict):
    date: str
    method_id: str
    sources: list[str]
    evidence: str
    text: str
    section: str
    file: NotRequired[str]


class ProjectInfo(TypedDict):
    key: str
    identity: str
    root: str


def project_key(identity: str) -> str:
    return "p-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def resolve_project(cwd: Path | str) -> ProjectScope | None:
    """The verifiable project of cwd from its Git common directory; None when there is none
    (not a repository, bare, missing main worktree, git failure). Never guessed from names."""
    from agentnave.isolated.repo import IsolationError, discover_repo

    try:
        repo = discover_repo(cwd)
    except (IsolationError, OSError, ValueError):
        return None
    return ProjectScope(
        key=project_key(repo.repo_identity), identity=repo.repo_identity, root=str(repo.main_root)
    )


def _check_key(key: str) -> str:
    if not PROJECT_KEY.fullmatch(key):
        raise ValueError(f"Invalid project key {key!r}")
    return key


def _source(value: str) -> str:
    if not _SOURCE.fullmatch(value):
        raise ValueError(f"Invalid experience source {value!r}")
    return value


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except FileNotFoundError:
        return None


def _text(path: Path) -> str:
    return (_read(path) or b"").decode("utf-8", "ignore")


def _append(body: str, line: str) -> str:
    return body + ("\n" if body and not body.endswith("\n") else "") + line


def _project_meta(home: Path, key: str) -> dict[str, str] | None:
    """PROJECT.json as string fields; None when absent. Raises ValueError when unreadable."""
    raw = _read(resolve_within_dir(home, PROJECTS_DIR, _check_key(key), PROJECT_FILE))
    if raw is None:
        return None
    meta: object = json.loads(raw)
    if not isinstance(meta, dict):
        raise ValueError(f"Unreadable {PROJECT_FILE} for {key}")
    fields = cast(dict[str, object], meta)
    return {name: value for name, value in fields.items() if isinstance(value, str)}


def _project_logs(home: Path, key: str) -> list[Path]:
    directory = resolve_within_dir(home, PROJECTS_DIR, _check_key(key), "logs")
    paths: list[Path] = []
    for entry in sorted(directory.glob("*.md")):
        try:
            path = resolve_within_dir(home, PROJECTS_DIR, key, "logs", entry.name)
        except ValueError:
            continue
        if path.is_file():
            paths.append(path)
    return paths


def _parse_observations(body: str, path: Path) -> list[Observation]:
    found: list[Observation] = []
    for line in body.splitlines():
        if match := _OBSERVATION.fullmatch(line.rstrip("\r")):
            found.append(
                {
                    "date": match[1],
                    "fact_id": match[2],
                    "source": match[3],
                    "text": match[4],
                    "file": str(path),
                }
            )
    return found


def _parse_methods(body: str, *, rel_file: str | None = None) -> list[Method]:
    found: list[Method] = []
    section = ""
    for raw_line in strip_frontmatter(body).splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if line.startswith("# "):
            section = ""
            continue
        if _METHOD_INDEX_LINE.match(line):
            continue
        if match := _METHOD.fullmatch(line):
            entry: Method = {
                "date": match[1],
                "method_id": match[2],
                "sources": match[3].split(","),
                "evidence": match[4],
                "text": match[5],
                "section": section,
            }
            if rel_file is not None:
                entry["file"] = rel_file
            found.append(entry)
            continue
        if line.startswith("- "):
            content = line[2:].strip()
            if not content:
                continue
            date_str = ""
            if date_match := _TRAILING_DATE.fullmatch(content):
                text_body = date_match[1].strip()
                if not text_body:
                    continue
                content = text_body
                date_str = date_match[2]
            entry = {
                "date": date_str,
                "method_id": "",
                "sources": [],
                "evidence": "",
                "text": content,
                "section": section,
            }
            if rel_file is not None:
                entry["file"] = rel_file
            found.append(entry)
    return found


def list_projects(bot: BotConfig) -> list[ProjectInfo]:
    """The projects this specialist has experience in, with the identity recorded for each."""
    home = bot.local_dir()
    try:
        base = resolve_within_dir(home, PROJECTS_DIR)
    except ValueError:
        return []
    if not base.is_dir():
        return []
    found: list[ProjectInfo] = []
    for entry in sorted(base.iterdir()):
        if not PROJECT_KEY.fullmatch(entry.name):
            continue
        try:
            meta = _project_meta(home, entry.name)
        except (OSError, ValueError):
            continue
        if meta is not None and project_key(meta.get("identity", "")) == entry.name:
            found.append(
                {"key": entry.name, "identity": meta["identity"], "root": meta.get("root", "")}
            )
    return found


def read_project_observations(bot: BotConfig, key: str) -> list[Observation]:
    """Work observations of one project, oldest file first; never another project's."""
    home = bot.local_dir()
    try:
        paths = _project_logs(home, key)
    except ValueError:
        return []
    return [item for path in paths for item in _parse_observations(_text(path), path)]


def methods_fingerprint(bot: BotConfig) -> str:
    try:
        raw = _read(resolve_within_dir(bot.local_dir(), METHODS_FILE))
    except ValueError:
        raw = None
    return hashlib.sha256(raw or b"").hexdigest()


def read_methods(bot: BotConfig) -> tuple[str, list[Method]]:
    """The cross-project methods (including one-level `methods/*.md`) and the `methods.md`
    fingerprint a later write must quote."""
    home = bot.local_dir()
    try:
        path = resolve_within_dir(home, METHODS_FILE)
    except ValueError:
        return hashlib.sha256(b"").hexdigest(), []
    raw = _read(path) or b""
    methods = _parse_methods(raw.decode("utf-8", "ignore"))
    for sub_path in _method_subpage_files(home):
        methods.extend(_parse_methods(_text(sub_path), rel_file=f"methods/{sub_path.name}"))
    return hashlib.sha256(raw).hexdigest(), methods


def recent_project_text(bot: BotConfig, key: str, limit: int) -> str:
    """The newest observation lines of one project within limit bytes, sources stripped."""
    lines: list[str] = []
    size = 0
    for item in reversed(read_project_observations(bot, key)):
        line = f"- [{item['date']}] [{item['fact_id']}] {item['text']}"
        size += len(line.encode("utf-8")) + 1
        if size > limit:
            break
        lines.append(line)
    return "\n".join(reversed(lines))


def _methods_index_lines(bot: BotConfig) -> list[str]:
    try:
        raw = _text(resolve_within_dir(bot.local_dir(), METHODS_FILE))
    except (OSError, ValueError):
        return []
    return [
        f"- {match[1].strip()}"
        for line in raw.splitlines()
        if (match := _METHOD_INDEX_LINE.match(line.rstrip("\r")))
    ]


def methods_text(bot: BotConfig, limit: int) -> str:
    _, all_methods = read_methods(bot)
    methods = [item for item in all_methods if not item.get("file")]
    index_lines = _methods_index_lines(bot)
    index_block: list[str] = ["## 子页目录", *index_lines] if index_lines else []
    index_bytes = sum(len(row.encode("utf-8")) + 1 for row in index_block)

    lines: list[str] = []
    size = 0
    current_section = ""
    principle_budget = max(0, limit - index_bytes)
    for item in methods:
        section = item.get("section", "")
        heading = f"## {section}" if section and section != current_section else None
        suffix = f" [{item['date']}]" if item["date"] else ""
        line = f"- {item['text']}{suffix}"
        added_size = (
            (len(heading.encode("utf-8")) + 1 if heading else 0) + len(line.encode("utf-8")) + 1
        )
        if size + added_size > principle_budget:
            break
        if heading is not None:
            lines.append(heading)
            current_section = section
        lines.append(line)
        size += added_size

    if index_block and size + index_bytes <= limit:
        lines.extend(index_block)
    elif index_lines:
        for row in index_block:
            row_bytes = len(row.encode("utf-8")) + 1
            if size + row_bytes > limit:
                break
            lines.append(row)
            size += row_bytes
    return "\n".join(lines)


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(UTC)


def _relative(bot: BotConfig, home: Path, path: Path) -> str:
    return PurePosixPath("bots", bot.id, *path.relative_to(home.resolve()).parts).as_posix()


def _write_if_unchanged(path: Path, before: bytes | None, data: bytes) -> bool:
    if _read(path) != before:
        return False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(path, data)
    return True


def _ensure_project_record(home: Path, project: ProjectScope) -> None:
    """Write or verify PROJECT.json; a key whose recorded identity differs is refused."""
    if project_key(project.identity) != project.key:
        raise ValueError("Project key does not match its identity")
    path = resolve_within_dir(home, PROJECTS_DIR, project.key, PROJECT_FILE)
    try:
        meta = _project_meta(home, project.key)
    except ValueError as exc:
        raise ValueError(f"Unreadable {PROJECT_FILE} for {project.key}") from exc
    if meta is not None:
        if meta.get("identity") != project.identity:
            raise ValueError(f"{PROJECT_FILE} of {project.key} records another project")
        return
    data = json.dumps(
        {"version": 1, "identity": project.identity, "root": project.root},
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(path, data + b"\n")


def apply_project_observations(
    bot: BotConfig,
    project: ProjectScope,
    proposals: Sequence[MemoryProposal],
    *,
    source: str,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> MemoryApplyResult:
    """Record what a succeeded task learned into its own project only, with its source; forget
    lines name the project's text or fact id. Profile-tier lines are observations too: v3 keeps
    no cross-project profile written from a task."""
    result = MemoryApplyResult()
    if os.environ.get("AGENTNAVE_PREVIEW"):
        return result
    _source(source)
    _check_key(project.key)
    when = _now(now)
    root_data = data_root if data_root is not None else app_data_root()
    items: list[tuple[MemoryProposal, str]] = []
    for proposal in proposals:
        cleaned, blocked = sanitize_memory_text(proposal.text)
        if blocked:
            result.skipped_secrets += 1
            continue
        if text := _one_line(cleaned):
            items.append((proposal, text))
    if not items:
        return result
    home = bot.local_dir()
    with bot_assets_fence(root_data, bot), bot_dir_lock(home, root_data):
        _ensure_project_record(home, project)
        month = resolve_within_dir(
            home, PROJECTS_DIR, project.key, "logs", when.strftime("%Y-%m.md")
        )
        paths = list(dict.fromkeys([*_project_logs(home, project.key), month]))
        before = {path: _read(path) for path in paths}
        text = {path: (before[path] or b"").decode("utf-8") for path in paths}
        for proposal, line in items:
            if proposal.action == "forget":
                hit = False
                for path in paths:
                    kept = [
                        row
                        for row in text[path].splitlines(keepends=True)
                        if not (
                            (m := _OBSERVATION.fullmatch(row.rstrip("\r\n")))
                            and line in (m[2], _one_line(m[4]))
                        )
                    ]
                    if "".join(kept) != text[path]:
                        text[path] = "".join(kept)
                        hit = True
                if hit:
                    result.forgotten += 1
                else:
                    result.duplicates += 1
                continue
            known = {
                _one_line(m[4])
                for path in paths
                for row in text[path].splitlines()
                if (m := _OBSERVATION.fullmatch(row.rstrip("\r")))
            }
            if line in known:
                result.duplicates += 1
                continue
            fact = f"- [{when.date().isoformat()}] [f-{uuid4().hex[:8]}] [src:{source}] {line}\n"
            text[month] = _append(text[month], fact)
        for path in paths:
            old = (before[path] or b"").decode("utf-8")
            if text[path] == old:
                continue
            relative = _relative(bot, home, path)
            if not _write_if_unchanged(path, before[path], text[path].encode("utf-8")):
                result.conflicts.append(relative)
                continue
            if path == month:
                old_lines = set(old.splitlines())
                result.written += sum(
                    row not in old_lines and _OBSERVATION.fullmatch(row) is not None
                    for row in text[path].splitlines()
                )
            record_bot_change(
                root_data, bot.id, by=source, file=relative, old=old, new=text[path], now=when
            )
    return result


def promote_method(
    bot: BotConfig,
    text: str,
    *,
    sources: Sequence[tuple[str, str]],
    evidence: str,
    expected_sha: str,
    by: str,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> str:
    """Add one verified, project-free method to methods.md and return the new fingerprint.

    sources name existing observations as (project key, fact id); evidence names where the
    verification lives. The text must not carry a source project's path or identity. Refuses
    when methods.md changed since expected_sha was read (no overwrite)."""
    if os.environ.get("AGENTNAVE_PREVIEW"):
        raise ValueError("Preview builds never write specialist methods")
    if not sources:
        raise ValueError("A method needs at least one source observation")
    _source(evidence)
    _source(by)
    cleaned, blocked = sanitize_memory_text(text)
    if blocked:
        raise ValueError("The method contains sensitive credentials")
    line = _one_line(cleaned)
    if not line:
        raise ValueError("The method text is empty")
    root_data = data_root if data_root is not None else app_data_root()
    home = bot.local_dir()
    when = _now(now)
    with bot_assets_fence(root_data, bot), bot_dir_lock(home, root_data):
        projects = {item["key"]: item for item in list_projects(bot)}
        refs: list[str] = []
        for key, fact_id in sources:
            info = projects.get(_check_key(key))
            if info is None:
                raise ValueError(f"Unknown source project {key}")
            if not any(item["fact_id"] == fact_id for item in read_project_observations(bot, key)):
                raise ValueError(f"Source observation {key}/{fact_id} does not exist")
            folded = line.casefold()
            for detail in (info["identity"], info["root"]):
                if detail and detail.casefold() in folded:
                    raise ValueError("A method must not carry its source project's paths")
            refs.append(f"{key}/{fact_id}")
        path = resolve_within_dir(home, METHODS_FILE)
        before = _read(path)
        if hashlib.sha256(before or b"").hexdigest() != expected_sha:
            raise ValueError("methods.md changed since it was read; read it again")
        old = (before or b"").decode("utf-8")
        if any(_one_line(item["text"]) == line for item in _parse_methods(old)):
            return hashlib.sha256(before or b"").hexdigest()
        new = _append(
            old,
            f"- [{when.date().isoformat()}] [m-{uuid4().hex[:8]}] [from:{','.join(refs)}] "
            f"[evidence:{evidence}] {line}\n",
        )
        if not _write_if_unchanged(path, before, new.encode("utf-8")):
            raise ValueError("methods.md changed while saving; read it again")
        record_bot_change(
            root_data, bot.id, by=by, file=_relative(bot, home, path), old=old, new=new, now=when
        )
        return hashlib.sha256(new.encode("utf-8")).hexdigest()


def retract_method(
    bot: BotConfig,
    method_id: str,
    *,
    expected_sha: str,
    by: str,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> str:
    """Remove one method by id unless methods.md changed since expected_sha; returns the new
    fingerprint."""
    if os.environ.get("AGENTNAVE_PREVIEW"):
        raise ValueError("Preview builds never write specialist methods")
    _source(by)
    root_data = data_root if data_root is not None else app_data_root()
    home = bot.local_dir()
    with bot_assets_fence(root_data, bot), bot_dir_lock(home, root_data):
        path = resolve_within_dir(home, METHODS_FILE)
        before = _read(path)
        if hashlib.sha256(before or b"").hexdigest() != expected_sha:
            raise ValueError("methods.md changed since it was read; read it again")
        old = (before or b"").decode("utf-8")
        new = "".join(
            row
            for row in old.splitlines(keepends=True)
            if not ((m := _METHOD.fullmatch(row.rstrip("\r\n"))) and m[2] == method_id)
        )
        if new == old:
            raise ValueError(f"Unknown method {method_id!r}")
        if not _write_if_unchanged(path, before, new.encode("utf-8")):
            raise ValueError("methods.md changed while saving; read it again")
        record_bot_change(
            root_data, bot.id, by=by, file=_relative(bot, home, path), old=old, new=new, now=now
        )
        return hashlib.sha256(new.encode("utf-8")).hexdigest()


type RecallScope = Literal["method", "project", "legacy"]


def _method_subpage_files(home: Path) -> list[Path]:
    try:
        methods_dir = resolve_within_dir(home, "methods")
    except ValueError:
        return []
    if methods_dir.is_symlink() or methods_dir.is_junction() or not methods_dir.is_dir():
        return []
    try:
        entries = sorted(methods_dir.iterdir())
    except OSError:
        return []
    return [
        entry
        for entry in entries
        if entry.name.endswith(".md")
        and not entry.name.startswith(".")
        and not entry.is_symlink()
        and entry.is_file()
    ]


def recall_scoped(
    home: Path, project: str | None, words: list[str]
) -> list[tuple[RecallScope, str, str, str, str]]:
    """(scope, date, id, text, file) for matching methods (including one-level `methods/*.md`),
    this project's observations, and legacy unscoped log facts."""
    from agentnave.bot_memory import parse_log_facts

    def hit(text: str) -> bool:
        folded = text.casefold()
        return any(word in folded for word in words)

    found: list[tuple[RecallScope, str, str, str, str]] = []
    try:
        ensure_safe_memory_root(home)
        home = home.resolve()
    except (OSError, ValueError):
        return []
    methods = _parse_methods(recall_text(home, home / METHODS_FILE) or "")
    found.extend(
        ("method", m["date"], m["method_id"], m["text"], "") for m in methods if hit(m["text"])
    )
    for sub_path in _method_subpage_files(home):
        for m in _parse_methods(recall_text(home, sub_path) or ""):
            if hit(m["text"]):
                found.append(
                    ("method", m["date"], m["method_id"], m["text"], f"methods/{sub_path.name}")
                )
    if project is not None:
        try:
            paths = _project_logs(home, project)
        except (OSError, ValueError):
            paths = []
        for path in paths:
            if not path.is_relative_to(home):
                continue
            for item in _parse_observations(recall_text(home, path) or "", path):
                if hit(item["text"]):
                    found.append(("project", item["date"], item["fact_id"], item["text"], ""))
    try:
        legacy = [
            fact
            for path in log_paths(home)
            for fact in parse_log_facts(recall_text(home, path) or "", path)
        ]
    except (OSError, ValueError):
        legacy = []
    found.extend(
        ("legacy", f["date"], f["fact_id"], f["text"], "") for f in legacy if hit(f["text"])
    )
    return found
