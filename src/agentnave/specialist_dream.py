"""Specialist hybrid-learning dream consolidation (ADR-0153, ADR-0154 §3–4, §6).

Server-side planning, snapshot/prompt preparation, strict verification, locked atomic commit,
partial-write reconciliation, structured run records, and non-leaking dream diary helpers for one
specialist project scope `(bot, scope)`.

Invariants:
- Never calls models, schedules runs, or adds in-process volatile state (`restart_safe`).
- Never writes in preview builds (`AGENTNAVE_PREVIEW`).
- Excludes retired `steward` and legacy non-v3 bots.
- Never mutates general memory, user rules, Skills, or raw project logs.
- Reuses Phase 4's lock order (`bot_assets_fence` -> `bot_dir_lock`) once per commit.
- Enforces ADR-0154 specialist dreaming: >= 1 trusted observation from this specialist & project
  (at least 1 from this round's new observations) may promote; natural-language `reason` replaces
  ASCII evidence prefixes; format errors never consume observations; natural Markdown `methods.md`
  written without rewriting untouched legacy lines; structured run records written to
  `dreams/runs/<run_id>.json`.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import Literal, TypedDict, cast
from uuid import uuid4

from agentnave.bot_memory import (
    bot_assets_fence,
    bot_dir_lock,
    bot_memory_lock,
    record_bot_change,
)
from agentnave.bot_projects import (
    METHODS_SUBPAGE_HEADINGS as _SUBPAGE_HEADINGS,
)
from agentnave.bot_projects import (
    Observation,
    ProjectInfo,
    list_projects,
    read_project_observations,
)
from agentnave.bot_roots import (
    BotAssetsBlocked,
    ensure_no_bots_migration,
    verify_bot_home,
)
from agentnave.bots import (
    DEFAULT_PROFILE_LIMIT_BYTES,
    STEWARD_BOT_ID,
    BotConfig,
    read_bots,
    resolve_within_dir,
)
from agentnave.dream_ledger import (
    DEFAULT_DREAM_LANG,
    DreamLang,
    is_english,
    normalize_dream_lang,
    prune_old_records,
    read_run_record,
    text_sha,
    write_run_record,
)
from agentnave.members import data_root as app_data_root
from agentnave.memory import HISTORY_DIR
from agentnave.memory_md import (
    description_line,
    frontmatter_line_count,
    is_valid_subpage_slug,
    join_preserving_eol,
    sanitize_memory_text,
)
from agentnave.store import write_file

DREAMS_DIR = "dreams"
SPECIALIST_STATE_DIR = "specialist-state"
METHODS_FILE = "methods.md"
DIARY_LOCK_KEY = "dreams-diary"
MAX_DIGEST_CHARS = 300

PROJECT_KEY = re.compile(r"p-[0-9a-f]{24}")
_FACT_ID = re.compile(r"f-[0-9a-f]{8}")
_METHOD_ID = re.compile(r"m-[0-9a-f]{8}")
_TEMP_METHOD_REF = re.compile(r"M\d{2,}")
_SOURCE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,127}")
_DAY_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
_LEGACY_METHOD_LINE = re.compile(
    r"- \[(\d{4}-\d{2}-\d{2})\] \[(m-[0-9a-f]{8})\] \[from:([^\]\s]+)\] "
    r"\[evidence:([^\]\s]+)\] (.+)"
)
_TRAILING_DATE = re.compile(r"^(.*?)\s+\[(\d{4}-\d{2}-\d{2})\]$")

_METHOD_INDEX_LINE = re.compile(r"^\s*-\s+methods/[a-z0-9][a-z0-9-]{0,63}\.md(?:\s+—|\s*$)")
_MAX_DESCRIPTION_CHARS = 200
_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_ABS_PATH_HINT = re.compile(
    r"(?:^|[\s\"'`(])(?:/(?:Users|home|var|tmp|private|opt|etc|Volumes)/[^\s\"'`)>]+|"
    r"[A-Za-z]:\\[^\s\"'`)>]+|\\\\[^\s\"'`)>]+|~/[^\s\"'`)>]+|file://[^\s\"'`)>]+)"
)
_GENERAL_MEMORY_TAG = re.compile(r"\[(?:stated|observed)\]", re.IGNORECASE)

UNTRUSTED_ORIGIN_PREFIXES: tuple[str, ...] = (
    "self:",
    "model:",
    "llm:",
    "dream:",
    "brief:",
    "prompt:",
    "relay:",
    "unverified:",
)

type DreamStatus = Literal["completed", "skipped", "failed", "conflict"]


class SpecialistDreamItem(TypedDict):
    bot: str
    scope: str


@dataclass(frozen=True, slots=True)
class DreamSourceRef:
    """Immutable reference to one observation included in a dream snapshot."""

    scope: str
    fact_id: str
    source: str
    date: str
    sha: str


@dataclass(frozen=True, slots=True)
class MethodRef:
    """Immutable reference to one existing method line in a methods page for this round."""

    ref: str
    line_index: int
    raw_line: str
    text: str
    date: str
    section: str
    method_id: str
    page: str = METHODS_FILE


@dataclass(frozen=True, slots=True)
class SpecialistDreamSnapshot:
    """Version and source snapshot sent to the model in `prepare_specialist_dream`."""

    day: str
    bot_id: str
    scope: str
    methods_sha: str
    project_logs_sha: str
    state_sha: str
    pending_sources: tuple[DreamSourceRef, ...]
    known_sources: tuple[DreamSourceRef, ...]
    known_methods: tuple[MethodRef, ...] = ()
    subpage_shas: Mapping[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True, slots=True)
class PreparedSpecialistDream:
    """Independent-context prompt and version snapshot for one `(bot, scope)` dream run."""

    bot_id: str
    scope: str
    day: str
    prompt: str
    snapshot: SpecialistDreamSnapshot
    lang: DreamLang = DEFAULT_DREAM_LANG


@dataclass(frozen=True, slots=True)
class SpecialistDreamResult:
    """Settlement result returned by `finish_specialist_dream` / `reconcile_specialist_dream`."""

    status: DreamStatus
    summary: str
    bot_id: str
    scope: str
    day: str
    promoted: int = 0
    retracted: int = 0
    replaced: int = 0
    duplicates: int = 0
    kept_in_log: int = 0
    rejected: int = 0
    consumed_sources: tuple[str, ...] = ()
    recovered: bool = False
    new_methods_sha: str | None = None
    rejected_reasons: tuple[str, ...] = ()
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class _PromoteOp:
    text: str
    sources: tuple[tuple[str, str], ...]
    reason: str
    applicability: str
    section: str
    target: MethodRef | None


@dataclass(frozen=True, slots=True)
class _RetractOp:
    target: MethodRef
    sources: tuple[tuple[str, str], ...]
    reason: str


@dataclass(frozen=True, slots=True)
class _SplitOp:
    subpage: str
    description: str
    targets: tuple[MethodRef, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class _RunAudit:
    digests: list[dict[str, str]]
    applied: list[dict[str, object]]
    unapplied: list[dict[str, object]]
    files: list[dict[str, str | None]]


def _status_result(
    status: DreamStatus,
    reason: str,
    *,
    bot_id: str,
    scope: str,
    day: str,
    run_id: str | None = None,
) -> SpecialistDreamResult:
    return SpecialistDreamResult(
        status=status,
        summary=f"{status}: {reason} (scope={scope})",
        bot_id=bot_id,
        scope=scope,
        day=day,
        run_id=run_id,
    )


def _is_preview() -> bool:
    return bool(os.environ.get("AGENTNAVE_PREVIEW"))


def _is_scoped_bot(bot: BotConfig) -> bool:
    return bool(getattr(bot, "scoped_memory", False))


def _check_day(day: str) -> str:
    if not _DAY_PATTERN.fullmatch(day):
        raise ValueError(f"Invalid dream day {day!r}; expected YYYY-MM-DD")
    date.fromisoformat(day)
    return day


def _check_scope(scope: str) -> str:
    if not PROJECT_KEY.fullmatch(scope):
        raise ValueError(f"Invalid specialist dream scope {scope!r}")
    return scope


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(UTC)


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _new_run_id(bot_id: str, day: str) -> str:
    return f"specialist-{bot_id}-{day}-{uuid4().hex[:8]}"


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except FileNotFoundError:
        return None


def _sha256(data: bytes | None) -> str:
    return hashlib.sha256(data or b"").hexdigest()


def _parse_method_refs(
    body: str, page: str = METHODS_FILE, offset: int = 0
) -> tuple[MethodRef, ...]:
    """Parse both legacy and natural Markdown methods with 0-based line indices and M01.. refs."""
    found: list[MethodRef] = []
    section = ""
    raw_lines = body.splitlines()
    start_idx = frontmatter_line_count(body)
    for idx in range(start_idx, len(raw_lines)):
        line = raw_lines[idx].rstrip("\r")
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if line.startswith("# "):
            section = ""
            continue
        if _METHOD_INDEX_LINE.match(line):
            continue
        if match := _LEGACY_METHOD_LINE.fullmatch(line):
            found.append(
                MethodRef(
                    page=page,
                    ref=f"M{offset + len(found) + 1:02d}",
                    line_index=idx,
                    raw_line=line,
                    text=match[5],
                    date=match[1],
                    section=section,
                    method_id=match[2],
                )
            )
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
            found.append(
                MethodRef(
                    page=page,
                    ref=f"M{offset + len(found) + 1:02d}",
                    line_index=idx,
                    raw_line=line,
                    text=content,
                    date=date_str,
                    section=section,
                    method_id="",
                )
            )
    return tuple(found)


def _observation_sha(item: Observation) -> str:
    raw = f"{item['date']}|{item['fact_id']}|{item['source']}|{_one_line(item['text'])}"
    return _sha256(raw.encode("utf-8"))


def _logs_fingerprint(observations: Sequence[Observation]) -> str:
    digest = hashlib.sha256()
    for item in observations:
        digest.update(_observation_sha(item).encode("ascii") + b"\n")
    return digest.hexdigest()


def _state_path(data_root: Path, bot_id: str) -> Path:
    return resolve_within_dir(data_root, DREAMS_DIR, SPECIALIST_STATE_DIR, f"{bot_id}.json")


def _load_state(data_root: Path, bot_id: str) -> tuple[str, dict[str, object]]:
    raw = _read_bytes(_state_path(data_root, bot_id))
    sha = _sha256(raw)
    if raw is None:
        return sha, {"version": 1, "bot_id": bot_id, "scopes": {}, "pending_commits": {}}
    parsed = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError(f"Invalid specialist dream state for {bot_id!r}")
    data = cast(dict[str, object], parsed)
    if data.get("bot_id") not in (None, bot_id):
        raise ValueError(f"Specialist dream state bot mismatch for {bot_id!r}")
    scopes = data.get("scopes")
    pending = data.get("pending_commits")
    return sha, {
        "version": 1,
        "bot_id": bot_id,
        "scopes": dict(cast(dict[str, object], scopes)) if isinstance(scopes, dict) else {},
        "pending_commits": (
            dict(cast(dict[str, object], pending)) if isinstance(pending, dict) else {}
        ),
    }


def _save_state(data_root: Path, bot_id: str, state: dict[str, object]) -> str:
    path = _state_path(data_root, bot_id)
    payload = (json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(path, payload)
    return _sha256(payload)


def _consumed_map(state: dict[str, object], scope: str) -> dict[str, dict[str, str]]:
    scopes = cast(dict[str, object], state.get("scopes", {}))
    raw_scope = scopes.get(scope)
    if not isinstance(raw_scope, dict):
        return {}
    raw_facts = cast(dict[str, object], raw_scope).get("consumed_facts")
    if not isinstance(raw_facts, dict):
        return {}
    return {
        fact_id: {
            "source": str(cast(dict[str, object], meta).get("source", "")),
            "sha": str(cast(dict[str, object], meta).get("sha", "")),
            "day": str(cast(dict[str, object], meta).get("day", "")),
        }
        for fact_id, meta in cast(dict[str, object], raw_facts).items()
        if isinstance(meta, dict)
    }


def _pending_commit_for(state: dict[str, object], scope: str) -> dict[str, object] | None:
    entry = cast(dict[str, object], state.get("pending_commits", {})).get(scope)
    return cast(dict[str, object], entry) if isinstance(entry, dict) else None


def _source_refs(
    scope: str, observations: Sequence[Observation], consumed: Mapping[str, Mapping[str, str]]
) -> tuple[tuple[DreamSourceRef, ...], tuple[DreamSourceRef, ...]]:
    known: list[DreamSourceRef] = []
    pending: list[DreamSourceRef] = []
    for item in observations:
        obs_sha = _observation_sha(item)
        ref = DreamSourceRef(scope, item["fact_id"], item["source"], item["date"], obs_sha)
        known.append(ref)
        prev = consumed.get(item["fact_id"])
        if prev is None or prev.get("sha") != obs_sha:
            pending.append(ref)
    return tuple(pending), tuple(known)


def _ensure_eligible_bot(bot: BotConfig, data_root: Path) -> Path:
    if bot.id == STEWARD_BOT_ID:
        raise ValueError("Steward bot is excluded from specialist dreaming")
    if not _is_scoped_bot(bot):
        raise ValueError(f"Specialist {bot.id!r} does not use v3 project-scoped memory")
    ensure_no_bots_migration(data_root, action="specialist dreaming")
    return verify_bot_home(bot, data_root)


def list_pending_scopes(bot: BotConfig, *, data_root: Path | None = None) -> list[str]:
    """Opaque project scopes of `bot` that have new unconsumed observations or pending recovery."""
    if _is_preview() or bot.id == STEWARD_BOT_ID or not _is_scoped_bot(bot):
        return []
    root_data = data_root if data_root is not None else app_data_root()
    ensure_no_bots_migration(root_data, action="planning specialist dreams")
    verify_bot_home(bot, root_data)
    _, state = _load_state(root_data, bot.id)
    scopes: list[str] = []
    for project in list_projects(bot):
        key = project["key"]
        if _pending_commit_for(state, key) is not None:
            scopes.append(key)
            continue
        observations = read_project_observations(bot, key)
        if observations and _source_refs(key, observations, _consumed_map(state, key))[0]:
            scopes.append(key)
    return sorted(scopes)


def plan_specialist_dreams(
    bots: Sequence[BotConfig] | None = None,
    *,
    day: str,
    data_root: Path | None = None,
) -> list[SpecialistDreamItem]:
    """Return `{bot, scope}` items for specialists with pending observations or pending recovery."""
    _check_day(day)
    if _is_preview():
        return []
    root_data = data_root if data_root is not None else app_data_root()
    ensure_no_bots_migration(root_data, action="planning specialist dreams")
    if bots is None:
        doc = read_bots(root_data)
        candidates: Sequence[BotConfig] = doc.bots if doc is not None else ()
    else:
        candidates = bots
    items: list[SpecialistDreamItem] = []
    for bot in sorted(candidates, key=lambda entry: entry.id):
        if bot.id == STEWARD_BOT_ID or not _is_scoped_bot(bot):
            continue
        for scope in list_pending_scopes(bot, data_root=root_data):
            items.append({"bot": bot.id, "scope": scope})
    return items


def _render_methods_block(methods: Sequence[MethodRef]) -> str:
    if not methods:
        return "(none)"
    lines: list[str] = []
    current_section = ""
    current_page = ""
    for item in methods:
        if item.page != current_page:
            current_page, current_section = item.page, ""
            lines.append(f"### {item.page}")
        if item.section and item.section != current_section:
            lines.append(f"### {item.section}")
            current_section = item.section
        suffix = f" [{item.date}]" if item.date else ""
        lines.append(f"- [{item.ref}] {item.text}{suffix}")
    return "\n".join(lines)


def _is_method_page_name(name: str) -> bool:
    return (
        name.endswith(".md")
        and not name.startswith(".")
        and name.isprintable()
        and not any(c in name for c in "/\\:")
    )


def _read_subpages(home: Path) -> dict[str, bytes]:
    try:
        directory = resolve_within_dir(home, "methods")
    except ValueError:
        return {}
    if not directory.is_dir():
        return {}
    pages: dict[str, bytes] = {}
    for entry in sorted(directory.iterdir()):
        if (
            not _is_method_page_name(entry.name)
            or entry.is_symlink()
            or entry.is_junction()
            or not entry.is_file()
        ):
            continue
        page = f"methods/{entry.name}"
        data = _read_bytes(resolve_within_dir(home, page))
        if data is not None:
            pages[page] = data
    return pages


def _all_method_refs(body: str, subpages: Mapping[str, bytes]) -> tuple[MethodRef, ...]:
    refs = list(_parse_method_refs(body))
    for page, data in subpages.items():
        refs.extend(_parse_method_refs(data.decode("utf-8"), page, len(refs)))
    return tuple(refs)


def _render_prompt(
    bot: BotConfig,
    scope: str,
    day: str,
    methods_sha: str,
    logs_sha: str,
    methods: Sequence[MethodRef],
    pending_obs: Sequence[Observation],
    *,
    methods_oversized: bool = False,
    has_methods_dir: bool = False,
    subpage_alerts: Sequence[str] = (),
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> str:
    en = is_english(lang)
    writing_language = {
        "zh": "按用户的语言偏好（lang=zh）用中文写新增方法、摘要和理由。保留已有方法原文。",
        "en": "Use the user's preferred language (lang=en) for new methods, digests and reasons.",
    }[lang]
    fmt_m = _render_methods_block(methods)
    fmt_p = (
        "\n".join(
            f"- [{o['fact_id']}] [{o['date']}] [src:{o['source']}] {o['text']}" for o in pending_obs
        )
        or "(none)"
    )
    split_rule = ""
    split_shape = ""
    if methods_oversized or has_methods_dir:
        split_rule = {
            "zh": (
                "7. `split` 拆页：`methods.md` 已超过 4096 字节（或已启用 `methods/` 子页），"
                "可用 `split` 把若干已有方法原样搬迁到 `methods/<slug>.md` 一层子页并在 `methods.md` "
                "维护目录索引（严格只拆一层，绝不拆子页）。\n"
            ),
            "en": (
                "7. `split`: `methods.md` exceeds 4096 bytes (or `methods/` subpages are already "
                "in use). You may use `split` to move existing methods verbatim into a single-level "
                "`methods/<slug>.md` subpage and maintain the index in `methods.md` (strictly one "
                "level; never split a subpage).\n"
            ),
        }[lang]
        split_shape = {
            "zh": (
                '- split: {"action":"split","subpage":"methods/<slug>.md","description":"<主题说明>",'
                '"targets":[{"target":"M01","old_text":"<精确原文>"}],"reason":"<自然语言拆页理由>"}\n'
            ),
            "en": (
                '- split: {"action":"split","subpage":"methods/<slug>.md","description":"<topic summary>",'
                '"targets":[{"target":"M01","old_text":"<exact existing line>"}],"reason":"<natural-language split reason>"}\n'
            ),
        }[lang]
    alerts_block = ""
    if methods_oversized or subpage_alerts:
        lines: list[str] = []
        if methods_oversized:
            lines.append(
                {
                    "zh": (
                        "- methods.md 已超过 4096 字节上限，建议用 `split` 归类到 `methods/<slug>.md`。"
                    ),
                    "en": (
                        "- methods.md exceeds the 4096-byte limit; consider using `split` to group methods into `methods/<slug>.md`."
                    ),
                }[lang]
            )
        lines.extend(f"- {a}" for a in subpage_alerts)
        alerts_block = (
            ({"zh": "\n## 长度提醒\n", "en": "\n## Size alerts\n"}[lang]) + "\n".join(lines) + "\n"
        )
    if en:
        return (
            "You are a Specialist experience organizer (output JSON proposals only; never edit "
            "any file, general memory, user rules, or Skills directly).\n"
            f"Target specialist: {bot.id}\nTarget scope: {scope}\nLocal date: {day}\n"
            f"expected_methods_sha: {methods_sha}\nexpected_logs_sha: {logs_sha}\n\n"
            "Organization rules (ADR-0154):\n"
            f"{writing_language}\n"
            "1. Base decisions strictly on the 'New pending observations' below. Never cite "
            "unprovided sources or speculate across projects. Do not translate or rewrite "
            "existing methods unless updating them with new evidence. Returning `keep_in_log` "
            "or `proposals: []` when nothing is reusable across projects is normal; never force "
            "artificial extractions.\n"
            "2. Separate project logs from cross-project methods: keep project-specific facts or "
            "private details via `keep_in_log`; promote reusable cross-project methods backed by "
            "at least 1 trusted real task observation from this specialist in this project via "
            "`promote` into `methods.md` (sources starting with `self:`/`model:`/`llm:`/`dream:`/"
            "`brief:`/`prompt:`/`relay:`/`unverified:` are untrusted).\n"
            f'3. Observation citations: always format `sources` as `["{scope}/<fact_id>"]` '
            "using the leading `f-xxxxxxxx` ID; never put `[src:...]` inside `sources`.\n"
            "4. Natural-language `reason`: every `promote` / `retract` must include a non-empty "
            "natural-language `reason` explaining the evidence and when it applies (never include "
            "secrets, local absolute paths, project directories/repo IDs, `p-...`, `f-...`, or "
            "`[stated]`/`[observed]` tags).\n"
            "5. `promote` format: write a concise single-line cross-project method in `text` "
            "(optional `section` heading and `applicability` condition); when replacing an entry "
            "in 'Existing cross-project methods', also include `target` (this round's ID such as "
            "`M01`) and `old_text` (exact existing line).\n"
            "6. `retract` format: use only when an existing method is outdated, conflicting, or "
            "redundant; provide `target` (e.g. `M01`), `old_text` (exact existing line), `reason`, "
            "and at least 1 trusted new observation in `sources`; touch each existing method at "
            "most once per round.\n"
            f"{split_rule}\n"
            "Output a single JSON object only (no extra prose; field names must match exactly):\n"
            f'{{"bot":"{bot.id}","scope":"{scope}","expected_methods_sha":"{methods_sha}",'
            f'"expected_logs_sha":"{logs_sha}",'
            f'"digests":[{{"source":"{scope}/<fact_id>","summary":"<one brief sentence>"}}],'
            '"proposals":[...]}\n\n'
            "Minimal valid structure for each action:\n"
            f'- keep_in_log: {{"action":"keep_in_log","sources":["{scope}/<fact_id>"],"reason":"<brief reason>"}}\n'
            f'- promote: {{"action":"promote","text":"<single-line cross-project method>","reason":"<evidence and applicability>",'
            f'"sources":["{scope}/<fact_id>"]}}'
            ' (optional `"section":"<group>"`, `"applicability":"<condition>"`; add `"target":"M01","old_text":"<exact line>"` to replace)\n'
            f'- retract: {{"action":"retract","target":"M01","old_text":"<exact existing line>",'
            f'"reason":"<natural-language retraction reason>","sources":["{scope}/<fact_id>"]}}\n'
            f"{split_shape}"
            f"{alerts_block}\n"
            "## Existing cross-project methods (deduplicate across pages; replace or retract by ID on its page; subpages cannot be split)\n"
            f"{fmt_m}\n\n"
            f"## New pending observations ({scope})\n{fmt_p}\n"
        )
    return (
        "你是专业员工经验整理器（仅输出 JSON 建议，严禁直接修改任何文件、通用记忆、用户规则或 Skill）。\n"
        f"目标员工: {bot.id}\n目标范围: {scope}\n本地日期: {day}\n"
        f"expected_methods_sha: {methods_sha}\nexpected_logs_sha: {logs_sha}\n\n"
        "整理规则（ADR-0154）：\n"
        f"{writing_language}\n"
        "1. 仅基于下方「本次新增待处理观察」判断，不得引用未提供来源或跨项目猜想；"
        "没有可跨项目复用的方法时输出 `keep_in_log` 或 `proposals: []` 是正常结果，切勿为了凑数机械提炼。\n"
        "2. 项目日志与跨项目方法分开：项目专有事实或含私料的观察输出 `keep_in_log`；"
        "来自本员工、本项目真实可信任务（>=1 条即可）且可跨项目复用的方法可输出 `promote` 写入 `methods.md`。"
        "（以 `self:`/`model:`/`llm:`/`dream:`/`brief:`/`prompt:`/`relay:`/`unverified:` 开头的来源不可信）。\n"
        f'3. 观察引用：`sources` 统一写成当前范围的引用数组 `["{scope}/<fact_id>"]`'
        "（`<fact_id>` 取观察行首的 `f-xxxxxxxx`），不要把 `[src:...]` 放进 `sources`。\n"
        "4. 自然语言 `reason`：每条 `promote` / `retract` 须附一句自然语言 `reason` 说明依据与适用场景"
        "（非空，严禁包含密钥、本机绝对路径、项目目录/仓库标识、`p-...`、`f-...` 或 `[stated]`/`[observed]` 标签）。\n"
        "5. `promote` 写法：`text` 用自然短句写清跨项目方法（可附可选 `section` 分组标题与可选 `applicability` 适用条件）；"
        "若替换「现有跨项目方法」中的某条，额外填 `target`（本轮临时编号如 `M01`）与 `old_text`（该条精确原文）。\n"
        "6. `retract` 写法：仅在现有方法过时、冲突或重复时使用；填 `target`（如 `M01`）、`old_text`（精确原文）、"
        "`reason` 与至少 1 条本次新增可信观察 `sources`；同一旧方法本轮最多操作一次。\n"
        f"{split_rule}\n"
        "只输出一个 JSON 对象（不要输出额外说明，字段名须严格匹配）：\n"
        f'{{"bot":"{bot.id}","scope":"{scope}","expected_methods_sha":"{methods_sha}",'
        f'"expected_logs_sha":"{logs_sha}",'
        f'"digests":[{{"source":"{scope}/<fact_id>","summary":"<一句简短摘要>"}}],'
        '"proposals":[...]}\n\n'
        "每种操作的最小可用结构：\n"
        f'- keep_in_log: {{"action":"keep_in_log","sources":["{scope}/<fact_id>"],"reason":"<简短原因>"}}\n'
        f'- promote: {{"action":"promote","text":"<单行跨项目方法>","reason":"<自然语言依据与适用场景>",'
        f'"sources":["{scope}/<fact_id>"]}}'
        '（可选 `"section":"<分组>"`、`"applicability":"<适用条件>"`；替换旧方法时加 `"target":"M01","old_text":"<精确原文>"`）\n'
        f'- retract: {{"action":"retract","target":"M01","old_text":"<精确原文>",'
        f'"reason":"<自然语言撤回理由>","sources":["{scope}/<fact_id>"]}}\n'
        f"{split_shape}"
        f"{alerts_block}\n"
        "## 现有跨项目方法（跨页查重，按编号原页替换或撤回，子页不能再拆）\n"
        f"{fmt_m}\n\n"
        f"## 本次新增待处理观察 ({scope})\n{fmt_p}\n"
    )


def prepare_specialist_dream(
    bot: BotConfig,
    scope: str,
    *,
    day: str,
    data_root: Path | None = None,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> PreparedSpecialistDream | None:
    """Build an independent-context model prompt and version snapshot for `(bot, scope)`."""
    eff_lang = normalize_dream_lang(lang)
    _check_day(day)
    _check_scope(scope)
    if _is_preview():
        raise ValueError("Preview builds never run specialist dreaming")
    root_data = data_root if data_root is not None else app_data_root()
    home = _ensure_eligible_bot(bot, root_data)
    if scope not in {item["key"] for item in list_projects(bot)}:
        raise ValueError(f"Unknown project scope {scope!r} for specialist {bot.id!r}")

    methods_bytes = _read_bytes(resolve_within_dir(home, METHODS_FILE))
    methods_sha = _sha256(methods_bytes)
    observations = read_project_observations(bot, scope)
    logs_sha = _logs_fingerprint(observations)
    state_sha, state = _load_state(root_data, bot.id)
    pending_commit = _pending_commit_for(state, scope)
    pending_refs, known_refs = _source_refs(scope, observations, _consumed_map(state, scope))
    if not pending_refs and pending_commit is None:
        return None

    pending_ids = {ref.fact_id for ref in pending_refs}
    subpages = _read_subpages(home)
    method_refs = _all_method_refs((methods_bytes or b"").decode("utf-8"), subpages)
    subpage_alerts = [
        {
            "zh": (
                f"子页 {page} 共 {len(data)} 字节，超过 {DEFAULT_PROFILE_LIMIT_BYTES}，建议请用户压缩（不可继续拆页）。"
            ),
            "en": (
                f"Subpage {page} is {len(data)} bytes (limit {DEFAULT_PROFILE_LIMIT_BYTES}); ask the user to trim it (subpages cannot be split)."
            ),
        }[eff_lang]
        for page, data in subpages.items()
        if len(data) > DEFAULT_PROFILE_LIMIT_BYTES
    ]
    prompt = _render_prompt(
        bot,
        scope,
        day,
        methods_sha,
        logs_sha,
        method_refs,
        [obs for obs in observations if obs["fact_id"] in pending_ids],
        methods_oversized=len(methods_bytes or b"") > DEFAULT_PROFILE_LIMIT_BYTES,
        has_methods_dir=bool(subpages),
        subpage_alerts=subpage_alerts,
        lang=eff_lang,
    )
    snapshot = SpecialistDreamSnapshot(
        day=day,
        bot_id=bot.id,
        scope=scope,
        methods_sha=methods_sha,
        project_logs_sha=logs_sha,
        state_sha=state_sha,
        pending_sources=pending_refs,
        known_sources=known_refs,
        known_methods=method_refs,
        subpage_shas={page: _sha256(data) for page, data in subpages.items()},
    )
    return PreparedSpecialistDream(bot.id, scope, day, prompt, snapshot, eff_lang)


def _history_has_entry(
    data_root: Path,
    bot_id: str,
    *,
    by: str,
    file: str,
    added: Sequence[str],
    removed: Sequence[str],
) -> bool:
    raw = _read_bytes(resolve_within_dir(data_root, HISTORY_DIR, f"bot-{bot_id}.jsonl"))
    if raw is None:
        return False
    want_added, want_removed = list(added), list(removed)
    for line in raw.decode("utf-8", "ignore").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            typed = cast(dict[str, object], entry)
            if (
                typed.get("by") == by
                and typed.get("file") == file
                and typed.get("added") == want_added
                and typed.get("removed") == want_removed
            ):
                return True
    return False


def _line_diff(old: str, new: str) -> tuple[list[str], list[str]]:
    old_lines, new_lines = old.splitlines(), new.splitlines()
    added: list[str] = []
    removed: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines).get_opcodes():
        if tag != "equal":
            removed.extend(old_lines[i1:i2])
            added.extend(new_lines[j1:j2])
    return added, removed


def _mark_consumed(
    state: dict[str, object], scope: str, facts: Mapping[str, Mapping[str, str]]
) -> None:
    scopes = cast(dict[str, object], state.setdefault("scopes", {}))
    raw_entry = scopes.get(scope)
    scope_entry: dict[str, object] = (
        cast(dict[str, object], raw_entry)
        if isinstance(raw_entry, dict)
        else {"consumed_facts": {}}
    )
    scopes[scope] = scope_entry
    raw_consumed = scope_entry.get("consumed_facts")
    consumed: dict[str, object] = (
        cast(dict[str, object], raw_consumed) if isinstance(raw_consumed, dict) else {}
    )
    scope_entry["consumed_facts"] = consumed
    for fact_id, meta in facts.items():
        consumed[fact_id] = {
            "source": str(meta.get("source", "")),
            "sha": str(meta.get("sha", "")),
            "day": str(meta.get("day", "")),
        }


def _write_specialist_run_record(
    data_root: Path,
    *,
    run_id: str,
    bot_id: str,
    scope: str,
    day: str,
    when: datetime,
    status: DreamStatus,
    summary: str,
    sources: Sequence[str],
    digests: Sequence[Mapping[str, object]],
    applied: Sequence[Mapping[str, object]],
    unapplied: Sequence[Mapping[str, object]],
    files: Sequence[Mapping[str, object]],
) -> None:
    if _is_preview():
        return
    record: dict[str, object] = {
        "run_id": run_id,
        "scope": scope,
        "bot": bot_id,
        "day": day,
        "at": _iso(when),
        "status": status,
        "summary": summary,
        "sources": list(sources),
        "digests": [dict(item) for item in digests],
        "applied": [dict(item) for item in applied],
        "unapplied": [dict(item) for item in unapplied],
        "files": [dict(item) for item in files],
        "undone": False,
    }
    write_run_record(data_root, record)
    prune_old_records(data_root, when)


_DIVERGED_RECONCILE_NOTE = "写入中断且内容已被改动，可能已有部分生效，请核对"
_DIVERGED_RECONCILE_NOTE_EN = (
    "Write was interrupted and content has changed; partial edits may have landed—please review"
)


def _reconcile_locked(
    bot: BotConfig,
    scope: str,
    home: Path,
    data_root: Path,
    now: datetime,
    *,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> tuple[bool, SpecialistDreamResult | None]:
    _, state = _load_state(data_root, bot.id)
    pending = _pending_commit_for(state, scope)
    if pending is None:
        return False, None
    day = str(pending.get("day", ""))
    by = str(pending.get("by", f"dream:{day}:{scope}"))
    rel_file = str(pending.get("file", f"bots/{bot.id}/{METHODS_FILE}"))
    added = [str(x) for x in cast(list[object], pending.get("added", []))]
    removed = [str(x) for x in cast(list[object], pending.get("removed", []))]
    consume_raw = pending.get("consume_facts")
    consume_facts = (
        cast(dict[str, dict[str, str]], consume_raw) if isinstance(consume_raw, dict) else {}
    )
    current_bytes = _read_bytes(resolve_within_dir(home, METHODS_FILE))
    current_sha = _sha256(current_bytes)
    current_lines = set((current_bytes or b"").decode("utf-8", "ignore").splitlines())
    pending_commits = cast(dict[str, object], state.setdefault("pending_commits", {}))
    consumed_ids = tuple(
        f"{fid}@{meta.get('source', '')}" for fid, meta in sorted(consume_facts.items())
    )

    # Completed run record already on disk: finish state bookkeeping without overwriting it.
    raw_run_id = pending.get("run_id")
    existing_record: dict[str, object] | None = None
    if isinstance(raw_run_id, str) and raw_run_id:
        with suppress(ValueError):
            existing_record = read_run_record(data_root, raw_run_id)
    if existing_record is not None and existing_record.get("status") == "completed":
        assert isinstance(raw_run_id, str)
        _mark_consumed(state, scope, consume_facts)
        pending_commits.pop(scope, None)
        _save_state(data_root, bot.id, state)
        return True, SpecialistDreamResult(
            status="completed",
            summary=f"completed: recovered_partial_commit (scope={scope})",
            bot_id=bot.id,
            scope=scope,
            day=day,
            consumed_sources=consumed_ids,
            recovered=True,
            new_methods_sha=current_sha,
            run_id=raw_run_id,
        )

    # A subpage-only commit leaves methods.md unchanged. Distinguish all-before,
    # all-after and interrupted multi-file writes before consuming observations.
    sub_before = sub_after = True
    for entry in cast(list[dict[str, object]], pending.get("audit_files", [])):
        page = entry.get("file")
        if not isinstance(page, str) or page == METHODS_FILE:
            continue
        if not page.startswith("methods/") or not _is_method_page_name(
            page.removeprefix("methods/")
        ):
            raise ValueError(
                {
                    "zh": "运行记录包含非法子页路径",
                    "en": "Run record contains an invalid subpage path",
                }[lang]
            )
        data = _read_bytes(resolve_within_dir(home, page))
        sha = _sha256(data) if data is not None else None
        sub_before &= sha == entry.get("before")
        sub_after &= sha == entry.get("after")
    if sub_before and current_sha == str(pending.get("methods_before_sha", "")):
        pending_commits.pop(scope, None)
        _save_state(data_root, bot.id, state)
        return True, None

    landed = current_sha == str(pending.get("methods_after_sha", "")) or (
        all(line in current_lines for line in added)
        and all(line not in current_lines for line in removed)
    )
    if not landed or not sub_after:
        # Never touch memory files, consume observations, or overwrite an existing run record.
        conflict_run_id = (
            raw_run_id
            if isinstance(raw_run_id, str) and raw_run_id and existing_record is None
            else _new_run_id(bot.id, day)
        )
        raw_applied = pending.get("applied")
        note = {"zh": (_DIVERGED_RECONCILE_NOTE), "en": (_DIVERGED_RECONCILE_NOTE_EN)}[lang]
        listed_items: list[dict[str, object]] = [
            {
                **cast(dict[str, object], entry),
                "adoptable": False,
                "reject_reason": note,
            }
            for entry in (cast(list[object], raw_applied) if isinstance(raw_applied, list) else [])
            if isinstance(entry, dict)
        ]
        result = SpecialistDreamResult(
            status="conflict",
            summary=f"conflict: partial_write_diverged (scope={scope}) — {note}",
            bot_id=bot.id,
            scope=scope,
            day=day,
            run_id=conflict_run_id,
        )
        _write_specialist_run_record(
            data_root,
            run_id=conflict_run_id,
            bot_id=bot.id,
            scope=scope,
            day=day,
            when=now,
            status=result.status,
            summary=result.summary,
            sources=consumed_ids,
            digests=[],
            applied=[],
            unapplied=listed_items,
            files=[],
        )
        pending_commits.pop(scope, None)
        _save_state(data_root, bot.id, state)
        return True, result
    if (added or removed) and not _history_has_entry(
        data_root, bot.id, by=by, file=rel_file, added=added, removed=removed
    ):
        record_bot_change(
            data_root,
            bot.id,
            by=by,
            file=rel_file,
            old=str(pending.get("old_methods", "")),
            new=str(pending.get("new_methods", "")),
            now=now,
        )
    raw_sub_hist = pending.get("sub_history")
    if isinstance(raw_sub_hist, list):
        for entry in cast(list[object], raw_sub_hist):
            if not isinstance(entry, dict):
                continue
            item = cast(dict[str, object], entry)
            sub_rel = item.get("file")
            sub_old = item.get("old")
            sub_new = item.get("new")
            if isinstance(sub_rel, str) and isinstance(sub_old, str) and isinstance(sub_new, str):
                sub_added, sub_removed = _line_diff(sub_old, sub_new)
                if (sub_added or sub_removed) and not _history_has_entry(
                    data_root, bot.id, by=by, file=sub_rel, added=sub_added, removed=sub_removed
                ):
                    record_bot_change(
                        data_root,
                        bot.id,
                        by=by,
                        file=sub_rel,
                        old=sub_old,
                        new=sub_new,
                        now=now,
                    )
    run_id = str(pending.get("run_id") or _new_run_id(bot.id, day))
    recovered_applied = (
        [
            cast(dict[str, object], x)
            for x in cast(list[object], pending.get("applied", []))
            if isinstance(x, dict)
        ]
        if isinstance(pending.get("applied"), list)
        else []
    )
    recovered_files: list[dict[str, object]] = (
        [
            cast(dict[str, object], x)
            for x in cast(list[object], pending.get("audit_files", []))
            if isinstance(x, dict)
        ]
        if isinstance(pending.get("audit_files"), list) and pending.get("audit_files")
        else [
            {
                "file": METHODS_FILE,
                "before": str(pending.get("methods_before_sha", "")),
                "after": current_sha,
            }
        ]
    )
    result = SpecialistDreamResult(
        status="completed",
        summary=f"completed: recovered_partial_commit (scope={scope})",
        bot_id=bot.id,
        scope=scope,
        day=day,
        consumed_sources=consumed_ids,
        recovered=True,
        new_methods_sha=current_sha,
        run_id=run_id,
    )
    _write_specialist_run_record(
        data_root,
        run_id=run_id,
        bot_id=bot.id,
        scope=scope,
        day=day,
        when=now,
        status=result.status,
        summary=result.summary,
        sources=consumed_ids,
        digests=[],
        applied=recovered_applied,
        unapplied=[],
        files=recovered_files,
    )
    _mark_consumed(state, scope, consume_facts)
    pending_commits.pop(scope, None)
    _save_state(data_root, bot.id, state)
    return True, result


def reconcile_specialist_dream(
    bot: BotConfig,
    scope: str,
    *,
    data_root: Path | None = None,
    lang: DreamLang = DEFAULT_DREAM_LANG,
    now: datetime | None = None,
) -> SpecialistDreamResult | None:
    """Repair an unfinished partial commit for `(bot, scope)` without duplicating history."""
    eff_lang = normalize_dream_lang(lang)
    _check_scope(scope)
    if _is_preview():
        raise ValueError("Preview builds never reconcile specialist dreaming")
    root_data = data_root if data_root is not None else app_data_root()
    home = _ensure_eligible_bot(bot, root_data)
    with bot_assets_fence(root_data, bot), bot_dir_lock(home, root_data):
        return _reconcile_locked(bot, scope, home, root_data, _now(now), lang=eff_lang)[1]


def _parse_model_payload(raw: str | Mapping[str, object]) -> dict[str, object]:
    if isinstance(raw, Mapping):
        return {str(k): v for k, v in raw.items()}
    text = raw.strip()
    if not text:
        raise ValueError("Empty model output")
    if match := _JSON_FENCE.search(text):
        text = match[1]
    else:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Model output JSON must be an object")
    return cast(dict[str, object], parsed)


def _is_trusted_origin(source: str) -> bool:
    folded = source.casefold()
    return bool(_SOURCE_TOKEN.fullmatch(source)) and not any(
        folded.startswith(prefix) for prefix in UNTRUSTED_ORIGIN_PREFIXES
    )


def _contains_project_leak(text: str, projects: Sequence[ProjectInfo]) -> bool:
    folded = text.casefold()
    for info in projects:
        for detail in (info["identity"], info["root"]):
            if detail and detail.casefold() in folded:
                return True
    return bool(
        _ABS_PATH_HINT.search(text)
        or PROJECT_KEY.search(text)
        or _FACT_ID.search(text)
        or _GENERAL_MEMORY_TAG.search(text)
    )


def _check_safe_text(
    raw: object, projects: Sequence[ProjectInfo], *, empty_err: str
) -> tuple[str | None, str | None]:
    if not isinstance(raw, str):
        return None, empty_err
    cleaned, blocked = sanitize_memory_text(raw)
    if blocked:
        return None, "secret_detected"
    line = _one_line(cleaned)
    if not line:
        return None, empty_err
    if _contains_project_leak(line, projects):
        return None, "project_leak_detected"
    return line, None


def _parse_digests(
    payload: Mapping[str, object],
    *,
    scope: str,
    projects: Sequence[ProjectInfo],
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> list[dict[str, str]]:
    redacted = {
        "zh": "（摘要疑似含敏感或项目私有信息，已丢弃）",
        "en": "(Digest omitted because it may contain sensitive or project-private information.)",
    }[lang]
    out: list[dict[str, str]] = []
    raw_digests = payload.get("digests")
    if isinstance(raw_digests, list):
        for entry in cast(list[object], raw_digests):
            if isinstance(entry, dict):
                typed = cast(dict[str, object], entry)
                src = typed.get("source")
                summary = typed.get("summary")
                if not isinstance(summary, str):
                    continue
                src_str = src.strip() if isinstance(src, str) and src.strip() else scope
            elif isinstance(entry, str):
                src_str, summary = scope, entry
            else:
                continue
            line, err = _check_safe_text(summary, projects, empty_err="empty_digest")
            if err in ("secret_detected", "project_leak_detected"):
                out.append({"source": src_str, "summary": redacted})
            elif line is not None:
                out.append({"source": src_str, "summary": line[:MAX_DIGEST_CHARS]})
        return out
    raw_single = payload.get("digest")
    if isinstance(raw_single, str) and raw_single.strip():
        line, err = _check_safe_text(raw_single, projects, empty_err="empty_digest")
        if err in ("secret_detected", "project_leak_detected"):
            out.append({"source": scope, "summary": redacted})
        elif line is not None:
            out.append({"source": scope, "summary": line[:MAX_DIGEST_CHARS]})
    return out


def _check_optional_str(item: Mapping[str, object], keys: Sequence[str]) -> bool:
    return all(
        item.get(key) is None or isinstance(item.get(key), str) for key in keys if key in item
    )


def _check_sources_shape(raw_sources: object, *, required: bool) -> str | None:
    if raw_sources is None:
        return "missing_sources_field" if required else None
    if not isinstance(raw_sources, list):
        return "invalid_sources_type"
    for entry in cast(list[object], raw_sources):
        if isinstance(entry, str):
            continue
        if isinstance(entry, dict):
            typed = cast(dict[str, object], entry)
            if not isinstance(typed.get("scope"), str) or not isinstance(typed.get("fact_id"), str):
                return "invalid_source_item_type"
            continue
        return "invalid_source_item_type"
    return None


def _check_proposals_format(raw_proposals: Sequence[object]) -> str | None:
    """Reject structural/type errors before touching state so format errors never consume sources."""
    for raw in raw_proposals:
        if not isinstance(raw, dict):
            return "invalid_proposal_shape"
        item = cast(dict[str, object], raw)
        action = item.get("action")
        if not isinstance(action, str) or not action.strip():
            return "invalid_action_type"
        act = action.strip()
        if act == "keep_in_log":
            if err := _check_sources_shape(item.get("sources"), required=False):
                return err
            if not _check_optional_str(item, ("reason",)):
                return "invalid_field_type"
        elif act in ("promote", "replace"):
            if act == "replace" and not (
                isinstance(item.get("target"), str) and str(item["target"]).strip()
            ):
                return "invalid_target_method"
            if not isinstance(item.get("text"), str):
                return "invalid_text_type"
            if err := _check_sources_shape(item.get("sources"), required=True):
                return err
            if not _check_optional_str(
                item,
                (
                    "reason",
                    "applicability",
                    "section",
                    "target",
                    "replaces",
                    "replaces_method_id",
                    "old_text",
                ),
            ):
                return "invalid_field_type"
        elif act in ("retract", "retire"):
            if err := _check_sources_shape(item.get("sources"), required=True):
                return err
            if not _check_optional_str(item, ("target", "method_id", "old_text", "reason")):
                return "invalid_field_type"
        elif act == "split":
            if not isinstance(item.get("subpage"), str) or not isinstance(
                item.get("description"), str
            ):
                return "invalid_field_type"
            if err := _check_sources_shape(item.get("sources"), required=False):
                return err
            if not _check_optional_str(item, ("reason",)):
                return "invalid_field_type"
            raw_targets = item.get("targets")
            if not isinstance(raw_targets, list) or not raw_targets:
                return "invalid_targets_type"
            for t in cast(list[object], raw_targets):
                if not isinstance(t, dict):
                    return "invalid_targets_type"
                td = cast(dict[str, object], t)
                if not isinstance(td.get("target"), str) or not isinstance(td.get("old_text"), str):
                    return "invalid_targets_type"
    return None


def _raw_refs_list(raw_sources: object) -> list[str]:
    if not isinstance(raw_sources, list):
        return []
    refs: list[str] = []
    for entry in cast(list[object], raw_sources):
        if isinstance(entry, str):
            refs.append(entry)
        elif isinstance(entry, dict):
            typed = cast(dict[str, object], entry)
            refs.append(f"{typed.get('scope', '')}/{typed.get('fact_id', '')}")
    return refs


def _safe_audit_text(value: object, *, redact: bool = False) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = _one_line(value)
    if not cleaned:
        return None
    if redact:
        return "[redacted:secret]"
    sanitized, blocked = sanitize_memory_text(cleaned)
    return "[redacted:secret]" if blocked else _one_line(sanitized)


def _unapplied_entry(
    item: Mapping[str, object], reject_reason: str, *, page: str
) -> dict[str, object]:
    redact = reject_reason == "secret_detected"
    return {
        "page": page,
        "action": str(item["action"]).strip(),
        "old_text": _safe_audit_text(item.get("old_text"), redact=redact),
        "new_text": _safe_audit_text(item.get("text"), redact=redact),
        "reason": _safe_audit_text(item.get("reason"), redact=redact) or "",
        "refs": _raw_refs_list(item.get("sources")),
        "adoptable": False,
        "reject_reason": reject_reason,
    }


def _parse_sources(
    raw_sources: object,
    *,
    scope: str,
    known_by_key: Mapping[tuple[str, str], DreamSourceRef],
    disk_by_key: Mapping[tuple[str, str], Observation],
) -> tuple[list[tuple[str, str, str]], str | None]:
    if not isinstance(raw_sources, list) or not raw_sources:
        return [], "missing_sources"
    resolved: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in cast(list[object], raw_sources):
        if isinstance(entry, dict):
            item = cast(dict[str, object], entry)
            src_scope, fact_id = str(item.get("scope", "")), str(item.get("fact_id", ""))
        elif isinstance(entry, str) and "/" in entry:
            src_scope, fact_id = entry.split("/", 1)
        else:
            return [], "invalid_source_format"
        if src_scope != scope or not _FACT_ID.fullmatch(fact_id):
            return [], "out_of_scope_source"
        pair = (src_scope, fact_id)
        if pair in seen:
            continue
        snap_ref, disk_obs = known_by_key.get(pair), disk_by_key.get(pair)
        if snap_ref is None or disk_obs is None:
            return [], "unknown_source"
        if _observation_sha(disk_obs) != snap_ref.sha:
            return [], "source_changed"
        if not _is_trusted_origin(disk_obs["source"]):
            return [], "untrusted_origin_source"
        seen.add(pair)
        resolved.append((src_scope, fact_id, disk_obs["source"]))
    return resolved, None


@dataclass(frozen=True, slots=True)
class _ValidationCtx:
    snapshot: SpecialistDreamSnapshot
    known_by_key: Mapping[tuple[str, str], DreamSourceRef]
    pending_keys: set[tuple[str, str]]
    disk_by_key: Mapping[tuple[str, str], Observation]
    projects: Sequence[ProjectInfo]
    methods_by_ref: Mapping[str, MethodRef]
    methods_by_legacy_id: Mapping[str, MethodRef]
    disk_methods_by_line: Mapping[tuple[str, int], MethodRef]
    touched_lines: set[str]


def _matches_exact_method_text(old_text: str, entry: MethodRef) -> bool:
    candidate = old_text.strip()
    accepted = {entry.text.strip(), entry.raw_line.strip()}
    if entry.date:
        accepted.add(f"{entry.text} [{entry.date}]".strip())
        accepted.add(f"- {entry.text} [{entry.date}]".strip())
    return candidate in accepted


def _target_token(item: Mapping[str, object]) -> str:
    action = str(item.get("action", "")).strip()
    if action in ("promote", "replace"):
        token = item.get("target") or item.get("replaces") or item.get("replaces_method_id")
    elif action in ("retract", "retire"):
        token = item.get("target") or item.get("method_id")
    else:
        return ""
    return token.strip() if isinstance(token, str) else ""


def _resolve_target_method(
    target_id: str, old_text: object, ctx: _ValidationCtx
) -> tuple[MethodRef | None, str | None]:
    token = target_id.strip()
    entry: MethodRef | None = None
    is_legacy = False
    if _TEMP_METHOD_REF.fullmatch(token):
        entry = ctx.methods_by_ref.get(token)
    elif _METHOD_ID.fullmatch(token):
        entry = ctx.methods_by_legacy_id.get(token)
        is_legacy = True
    else:
        return None, "invalid_target_method"
    if entry is None:
        return None, "unknown_target_method"
    if "[stated]" in entry.raw_line.casefold():
        return None, "protected_stated_method"
    disk_entry = ctx.disk_methods_by_line.get((entry.page, entry.line_index))
    if disk_entry is None or disk_entry.raw_line != entry.raw_line:
        return None, "target_method_changed"
    if isinstance(old_text, str) and old_text.strip():
        if not _matches_exact_method_text(old_text, entry):
            return None, "target_text_mismatch"
    elif not is_legacy:
        return None, "missing_old_text"
    if entry.ref in ctx.touched_lines:
        return None, "conflicting_method_edit"
    return entry, None


def _validate_promote(
    item: dict[str, object], ctx: _ValidationCtx, out: list[_PromoteOp]
) -> str | None:
    sources, err = _parse_sources(
        item.get("sources"),
        scope=ctx.snapshot.scope,
        known_by_key=ctx.known_by_key,
        disk_by_key=ctx.disk_by_key,
    )
    if err is not None:
        return err
    if not any((s, fid) in ctx.pending_keys for s, fid, _ in sources):
        return "no_pending_source_cited"

    reason, err = _check_safe_text(item.get("reason"), ctx.projects, empty_err="missing_reason")
    if err is not None or reason is None:
        return err or "missing_reason"

    line, err = _check_safe_text(item.get("text"), ctx.projects, empty_err="empty_method_text")
    if err is not None or line is None:
        return err or "empty_method_text"

    app_line = ""
    raw_app = item.get("applicability")
    if isinstance(raw_app, str) and raw_app.strip():
        checked_app, err = _check_safe_text(
            raw_app, ctx.projects, empty_err="missing_applicability"
        )
        if err is not None:
            return err
        app_line = checked_app or ""

    section_line = ""
    raw_sec = item.get("section")
    if isinstance(raw_sec, str) and raw_sec.strip():
        checked_sec, err = _check_safe_text(raw_sec, ctx.projects, empty_err="empty_section")
        if err is not None:
            return err
        section_line = (checked_sec or "").lstrip("#").strip()

    target_ref: MethodRef | None = None
    if target_raw := _target_token(item):
        target_ref, err = _resolve_target_method(target_raw, item.get("old_text"), ctx)
        if err is not None or target_ref is None:
            return err or "unknown_target_method"
        ctx.touched_lines.add(target_ref.ref)

    out.append(
        _PromoteOp(
            text=line,
            sources=tuple((s, f) for s, f, _ in sources),
            reason=reason,
            applicability=app_line,
            section=section_line,
            target=target_ref,
        )
    )
    return None


def _validate_retract(
    item: dict[str, object], ctx: _ValidationCtx, out: list[_RetractOp]
) -> str | None:
    target_ref, err = _resolve_target_method(_target_token(item), item.get("old_text"), ctx)
    if err is not None or target_ref is None:
        return err or "unknown_target_method"
    sources, err = _parse_sources(
        item.get("sources"),
        scope=ctx.snapshot.scope,
        known_by_key=ctx.known_by_key,
        disk_by_key=ctx.disk_by_key,
    )
    if err is not None:
        return err
    if not any((s, fid) in ctx.pending_keys for s, fid, _ in sources):
        return "no_pending_source_cited"
    reason, err = _check_safe_text(item.get("reason"), ctx.projects, empty_err="missing_reason")
    if err is not None or reason is None:
        return err or "missing_reason"
    ctx.touched_lines.add(target_ref.ref)
    out.append(_RetractOp(target_ref, tuple((s, f) for s, f, _ in sources), reason))
    return None


def _methods_subpage_problem(home: Path, subpage: object) -> str | None:
    if not isinstance(subpage, str) or "\\" in subpage or ".." in subpage:
        return "invalid_subpage_path"
    parts = subpage.split("/")
    if len(parts) != 2 or parts[0] != "methods" or not parts[1].endswith(".md"):
        return "invalid_subpage_path"
    if not is_valid_subpage_slug(parts[1][: -len(".md")]):
        return "invalid_subpage_slug"
    if sanitize_memory_text(subpage)[1]:
        return "secret_detected"
    try:
        methods_dir = resolve_within_dir(home, "methods")
        target = resolve_within_dir(home, subpage)
    except ValueError:
        return "invalid_subpage_path"
    if methods_dir.is_symlink() or methods_dir.is_junction():
        return "invalid_subpage_path"
    if methods_dir.exists() and not methods_dir.is_dir():
        return "invalid_subpage_path"
    if target.is_symlink():
        return "invalid_subpage_path"
    if target.exists() and not target.is_file():
        return "invalid_subpage_path"
    return None


def _validate_split(
    item: dict[str, object],
    ctx: _ValidationCtx,
    home: Path,
    out: list[_SplitOp],
    *,
    allow_split: bool = True,
) -> str | None:
    if not allow_split:
        return "methods_not_oversized"
    subpage = item.get("subpage")
    if err := _methods_subpage_problem(home, subpage):
        return err
    raw_desc = item.get("description")
    if not isinstance(raw_desc, str) or "\n" in raw_desc or "\r" in raw_desc:
        return "invalid_description"
    desc, err = _check_safe_text(raw_desc, ctx.projects, empty_err="missing_description")
    if err is not None or desc is None:
        return err or "missing_description"
    if len(desc) > _MAX_DESCRIPTION_CHARS:
        return "description_too_long"
    reason, err = _check_safe_text(item.get("reason"), ctx.projects, empty_err="missing_reason")
    if err is not None or reason is None:
        return err or "missing_reason"
    raw_targets = item.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        return "missing_split_targets"
    resolved: list[MethodRef] = []
    seen_lines: set[int] = set()
    for entry in cast(list[object], raw_targets):
        if not isinstance(entry, dict):
            return "invalid_targets_type"
        td = cast(dict[str, object], entry)
        t_id, old_text = td.get("target"), td.get("old_text")
        if not isinstance(t_id, str) or not isinstance(old_text, str) or not old_text.strip():
            return "invalid_target_method"
        ref, err = _resolve_target_method(t_id, old_text, ctx)
        if err is not None or ref is None:
            return err or "unknown_target_method"
        if ref.page != METHODS_FILE:
            return "cannot_split_subpage"
        if ref.line_index in seen_lines:
            return "conflicting_method_edit"
        seen_lines.add(ref.line_index)
        resolved.append(ref)
    for ref in resolved:
        ctx.touched_lines.add(ref.ref)
    resolved.sort(key=lambda r: r.line_index)
    out.append(_SplitOp(cast(str, subpage), desc, tuple(resolved), reason))
    return None


def _validate_proposals(
    proposals: Sequence[object],
    *,
    snapshot: SpecialistDreamSnapshot,
    disk_obs: Sequence[Observation],
    projects: Sequence[ProjectInfo],
    disk_methods: Sequence[MethodRef],
    home: Path | None = None,
    allow_split: bool = True,
) -> tuple[
    list[_PromoteOp], list[_RetractOp], list[_SplitOp], int, list[str], list[dict[str, object]]
]:
    legacy_ids = Counter(m.method_id for m in snapshot.known_methods if m.method_id)
    ctx = _ValidationCtx(
        snapshot=snapshot,
        known_by_key={(ref.scope, ref.fact_id): ref for ref in snapshot.known_sources},
        pending_keys={(ref.scope, ref.fact_id) for ref in snapshot.pending_sources},
        disk_by_key={(snapshot.scope, obs["fact_id"]): obs for obs in disk_obs},
        projects=projects,
        methods_by_ref={m.ref: m for m in snapshot.known_methods},
        methods_by_legacy_id={
            m.method_id: m for m in snapshot.known_methods if legacy_ids[m.method_id] == 1
        },
        disk_methods_by_line={(m.page, m.line_index): m for m in disk_methods},
        touched_lines=set(),
    )
    promotes: list[_PromoteOp] = []
    retracts: list[_RetractOp] = []
    splits: list[_SplitOp] = []
    kept_in_log = 0
    rejected: list[str] = []
    unapplied: list[dict[str, object]] = []
    for raw in proposals:
        item = cast(dict[str, object], raw)
        action = str(item.get("action", "")).strip()
        token = _target_token(item)
        target = ctx.methods_by_ref.get(token) or ctx.methods_by_legacy_id.get(token)
        page = target.page if target else METHODS_FILE
        if item.get("page", page) != page:
            err = "invalid_method_page"
        elif action == "keep_in_log":
            kept_in_log += 1
            continue
        elif action in ("promote", "replace"):
            err = _validate_promote(item, ctx, promotes)
        elif action in ("retract", "retire"):
            err = _validate_retract(item, ctx, retracts)
        elif action == "split":
            err = _validate_split(item, ctx, home or Path("."), splits, allow_split=allow_split)
        else:
            err = "unsupported_action"
        if err:
            rejected.append(err)
            unapplied.append(_unapplied_entry(item, err, page=page))
    return promotes, retracts, splits, kept_in_log, rejected, unapplied


def _format_method_text(
    text: str, applicability: str, *, lang: DreamLang = DEFAULT_DREAM_LANG
) -> str:
    if not applicability or applicability.casefold() in text.casefold():
        return text
    if is_english(lang):
        return f"{text} (applies to: {applicability})"
    return f"{text}（适用：{applicability}）"


_MD_ATX_HEADING = re.compile(r"^\s{0,3}#{1,6}(?:[ \t]|$)")
_MD_SETEXT_UNDERLINE = re.compile(r"^\s{0,3}(?:=+|-+)\s*$")


def _is_heading_boundary(lines: Sequence[str], idx: int) -> bool:
    stripped = lines[idx].rstrip("\r\n")
    if _MD_ATX_HEADING.match(stripped):
        return True
    return (
        idx + 1 < len(lines)
        and bool(stripped.strip())
        and not stripped.lstrip().startswith("-")
        and bool(_MD_SETEXT_UNDERLINE.match(lines[idx + 1].rstrip("\r\n")))
    )


def _insert_under_section(
    lines: list[str], section: str, new_line_with_nl: str
) -> tuple[bool, bool]:
    """Insert a bullet under `## <section>`, creating the section at the end if absent.
    Returns `(created_heading, inserted_blank_before_heading)`."""
    heading_idx: int | None = None
    for idx, row in enumerate(lines):
        stripped = row.rstrip("\r\n")
        if stripped.startswith("## ") and stripped[3:].strip() == section:
            heading_idx = idx
            break
    if heading_idx is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        added_blank = False
        if lines and lines[-1].strip():
            lines.append("\n")
            added_blank = True
        lines.append(f"## {section}\n")
        lines.append(new_line_with_nl)
        return True, added_blank
    insert_at = heading_idx + 1
    while insert_at < len(lines):
        if _is_heading_boundary(lines, insert_at):
            break
        insert_at += 1
    # Insert before trailing blank lines of the section.
    while insert_at > heading_idx + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    if insert_at > 0 and not lines[insert_at - 1].endswith("\n"):
        lines[insert_at - 1] += "\n"
    lines.insert(insert_at, new_line_with_nl)
    return False, False


def _insert_unsectioned(lines: list[str], new_line_with_nl: str) -> None:
    """Insert an unsectioned bullet without letting an existing `## ` heading capture it."""
    first_section = next(
        (idx for idx, row in enumerate(lines) if row.rstrip("\r\n").startswith("## ")),
        None,
    )
    if first_section is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(new_line_with_nl)
        return
    insert_at = first_section
    while insert_at > 0 and not lines[insert_at - 1].strip():
        insert_at -= 1
    if insert_at > 0 and not lines[insert_at - 1].endswith("\n"):
        lines[insert_at - 1] += "\n"
    lines.insert(insert_at, new_line_with_nl)


def _upsert_methods_index(
    lines: list[str], subpage: str, description: str, *, lang: DreamLang
) -> tuple[str, str | None, bool]:
    index_line = f"- {subpage} — {description}\n"
    pattern = re.compile(rf"^\s*-\s+{re.escape(subpage)}(?:\s+—|\s*$)")
    heading_idx = next(
        (idx for idx, row in enumerate(lines) if row.strip() in _SUBPAGE_HEADINGS.values()),
        None,
    )
    if heading_idx is not None:
        idx = heading_idx + 1
        while idx < len(lines) and not _is_heading_boundary(lines, idx):
            stripped = lines[idx].rstrip("\r\n")
            if pattern.match(stripped):
                prev = stripped
                lines[idx] = index_line
                return index_line.rstrip("\n"), prev, False
            idx += 1
    heading = lines[heading_idx].strip() if heading_idx is not None else _SUBPAGE_HEADINGS[lang]
    _created, added_blank = _insert_under_section(lines, heading.removeprefix("## "), index_line)
    return index_line.rstrip("\n"), None, added_blank


def _deduplicate_promotes(
    methods: Sequence[MethodRef],
    promotes: Sequence[_PromoteOp],
    retracts: Sequence[_RetractOp],
    when: datetime,
    *,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> tuple[list[_PromoteOp], list[dict[str, object]]]:
    """Deduplicate across all pages before applying edits in file-local line coordinates."""
    removed = {(op.target.page, op.target.line_index) for op in retracts}
    counts = Counter(
        _one_line(m.text).casefold() for m in methods if (m.page, m.line_index) not in removed
    )
    accepted: list[_PromoteOp] = []
    duplicates: list[dict[str, object]] = []
    for op in promotes:
        full_text = _format_method_text(op.text, op.applicability, lang=lang)
        norm = _one_line(full_text).casefold()
        target = op.target
        old_norm = _one_line(target.text).casefold() if target else None
        if counts[norm] > int(norm == old_norm):
            duplicates.append(
                {
                    "page": target.page if target else METHODS_FILE,
                    "action": "replace" if target else "promote",
                    "old_text": target.raw_line if target else None,
                    "new_text": f"- {full_text} [{when.date().isoformat()}]",
                    "reason": op.reason,
                    "refs": [f"{s}/{f}" for s, f in op.sources],
                    "adoptable": False,
                    "reject_reason": "duplicate_method",
                }
            )
            continue
        if old_norm is not None:
            counts[old_norm] -= 1
        counts[norm] += 1
        accepted.append(op)
    return accepted, duplicates


def _apply_method_ops(
    old_text: str,
    promotes: Sequence[_PromoteOp],
    retracts: Sequence[_RetractOp],
    when: datetime,
    splits: Sequence[_SplitOp] = (),
    *,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> tuple[str, list[dict[str, object]]]:
    """Apply one page's validated edits without rewriting untouched existing lines."""
    retract_lines = {op.target.line_index for op in retracts}
    split_lines = {ref.line_index for op in splits for ref in op.targets}
    applied_records: list[dict[str, object]] = []
    for op in retracts:
        applied_records.append(
            {
                "page": op.target.page,
                "action": "retract",
                "old_text": op.target.raw_line,
                "new_text": None,
                "prev_line": op.target.line_index + 1,
                "reason": op.reason,
                "refs": [f"{s}/{f}" for s, f in op.sources],
            }
        )

    in_place_replacements: dict[int, str] = {}
    removed_for_move: set[int] = set(split_lines)
    to_insert: list[tuple[str, str, dict[str, object]]] = []
    day_str = when.date().isoformat()

    for op in promotes:
        full_text = _format_method_text(op.text, op.applicability, lang=lang)
        new_bullet = f"- {full_text} [{day_str}]"
        if op.target is not None:
            rec: dict[str, object] = {
                "page": op.target.page,
                "action": "replace",
                "old_text": op.target.raw_line,
                "new_text": new_bullet,
                "prev_line": op.target.line_index + 1,
                "reason": op.reason,
                "refs": [f"{s}/{f}" for s, f in op.sources],
            }
            if not op.section or op.section == op.target.section:
                in_place_replacements[op.target.line_index] = new_bullet + "\n"
            else:
                removed_for_move.add(op.target.line_index)
                to_insert.append((op.section, new_bullet + "\n", rec))
            applied_records.append(rec)
        else:
            rec = {
                "page": METHODS_FILE,
                "action": "promote",
                "old_text": None,
                "new_text": new_bullet,
                "prev_line": None,
                "reason": op.reason,
                "refs": [f"{s}/{f}" for s, f in op.sources],
            }
            to_insert.append((op.section, new_bullet + "\n", rec))
            applied_records.append(rec)

    # Section placement must never treat YAML content as Markdown headings.
    fm = frontmatter_line_count(old_text)
    original = old_text.splitlines(keepends=True)
    lines: list[str] = []
    for idx, row in enumerate(original[fm:], fm):
        if idx in retract_lines or idx in removed_for_move:
            continue
        if idx in in_place_replacements:
            lines.append(in_place_replacements[idx])
        else:
            lines.append(row)

    for section, bullet_nl, rec in to_insert:
        if section:
            created_sec, added_blank = _insert_under_section(lines, section, bullet_nl)
            if created_sec:
                rec["created_section"] = section
                if not added_blank:
                    rec["created_section_blank"] = False
        else:
            _insert_unsectioned(lines, bullet_nl)

    for op in splits:
        index_line, prev_index_line, index_blank = _upsert_methods_index(
            lines, op.subpage, op.description, lang=lang
        )
        split_rec: dict[str, object] = {
            "page": METHODS_FILE,
            "action": "split",
            "subpage": op.subpage,
            "description": op.description,
            "moved_lines": [ref.raw_line for ref in op.targets],
            "prev_lines": [ref.line_index + 1 for ref in op.targets],
            "index_line": index_line,
            "prev_index_line": prev_index_line,
            "reason": op.reason,
        }
        if not index_blank:
            split_rec["index_blank"] = False
        applied_records.append(split_rec)

    return join_preserving_eol(
        [row.rstrip("\r\n") for row in [*original[:fm], *lines]], old_text
    ), applied_records


def _commit_methods_with_checkpoint(
    *,
    bot: BotConfig,
    scope: str,
    day: str,
    run_id: str,
    home: Path,
    data_root: Path,
    state: dict[str, object],
    old_bytes: bytes | None,
    old_text: str,
    new_text: str,
    consume_facts: dict[str, dict[str, str]],
    when: datetime,
    before_write_hook: Callable[[str], None] | None = None,
    applied_records: Sequence[Mapping[str, object]] = (),
    audit_files: Sequence[Mapping[str, object]] = (),
    sub_history: Sequence[tuple[str, str, str]] = (),
    subpages: Mapping[str, bytes],
    updates: Mapping[str, str],
) -> str:
    methods_path = resolve_within_dir(home, METHODS_FILE)
    rel_file = PurePosixPath("bots", bot.id, METHODS_FILE).as_posix()
    by = f"dream:{day}:{scope}"
    added, removed = _line_diff(old_text, new_text)
    new_bytes = new_text.encode("utf-8")
    pending_commits = cast(dict[str, object], state.setdefault("pending_commits", {}))
    pending_commits[scope] = {
        "run_id": run_id,
        "day": day,
        "by": by,
        "file": rel_file,
        "methods_before_sha": _sha256(old_bytes),
        "methods_after_sha": _sha256(new_bytes),
        "old_methods": old_text,
        "new_methods": new_text,
        "added": added,
        "removed": removed,
        "consume_facts": consume_facts,
        "applied": [dict(r) for r in applied_records],
        "audit_files": [dict(f) for f in audit_files],
        "sub_history": [{"file": f, "old": o, "new": n} for f, o, n in sub_history],
    }
    _save_state(data_root, bot.id, state)
    backups: list[tuple[Path, bytes | None, bool, bytes]] = []
    try:
        # Write the destination before removing moved lines from the parent.
        for page, body in updates.items():
            path = resolve_within_dir(home, page)
            before = subpages.get(page)
            after = body.encode("utf-8")
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if _read_bytes(path) != before:
                raise ValueError("methods_changed_before_write")
            write_file(path, after)
            backups.append((path, before, before is None, after))
        if _read_bytes(methods_path) != old_bytes or any(
            _read_bytes(resolve_within_dir(home, page)) != body.encode("utf-8")
            for page, body in updates.items()
        ):
            raise ValueError("methods_changed_before_write")
        if old_text != new_text:
            write_file(methods_path, new_bytes)
    except BaseException:
        if _rollback_subpages(backups):
            pending_commits.pop(scope, None)
            _save_state(data_root, bot.id, state)
        raise
    if before_write_hook is not None:
        before_write_hook("after_methods_write")
    if (added or removed) and not _history_has_entry(
        data_root, bot.id, by=by, file=rel_file, added=added, removed=removed
    ):
        record_bot_change(
            data_root, bot.id, by=by, file=rel_file, old=old_text, new=new_text, now=when
        )
    if before_write_hook is not None:
        before_write_hook("after_history_write")
    return _sha256(new_bytes)


def _plan_subpages(
    subpages: Mapping[str, bytes],
    promotes: Sequence[_PromoteOp],
    retracts: Sequence[_RetractOp],
    splits: Sequence[_SplitOp],
    applied_records: list[dict[str, object]],
    when: datetime,
    *,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> dict[str, str]:
    """Edit existing rows first, then append moved lines. Undo uses the reverse order."""
    updates: dict[str, str] = {}
    pages = {op.target.page for op in [*promotes, *retracts] if op.target}
    for page in sorted(pages - {METHODS_FILE}):
        old = subpages[page].decode("utf-8")
        new, records = _apply_method_ops(
            old,
            [op for op in promotes if op.target and op.target.page == page],
            [op for op in retracts if op.target.page == page],
            when,
            lang=lang,
        )
        if new != old:
            applied_records.extend(records)
            updates[page] = new

    split_recs = [rec for rec in applied_records if rec.get("action") == "split"]
    for split, rec in zip(splits, split_recs, strict=True):
        page = split.subpage
        created = page not in subpages
        old = updates.get(page, subpages.get(page, b"").decode("utf-8"))
        lines = old.splitlines()
        if created and page not in updates:
            lines = ["---", description_line(split.description), "---", ""]
        added: list[str] = []
        existing = set(lines)
        for ref in split.targets:
            if ref.raw_line not in existing:
                existing.add(ref.raw_line)
                added.append(ref.raw_line)
        rec["subpage_created"] = created and page not in updates
        rec["added_to_subpage"] = added
        updates[page] = join_preserving_eol([*lines, *added], old)
    return updates


def _rollback_subpages(backups: Sequence[tuple[Path, bytes | None, bool, bytes]]) -> bool:
    ok = True
    for sub_path, old_bytes, created, written_bytes in reversed(backups):
        try:
            resolve_within_dir(sub_path.parent.parent, "methods", sub_path.name)
            if _read_bytes(sub_path) != written_bytes:
                ok = False
                continue
            if created:
                sub_path.unlink(missing_ok=True)
                with suppress(OSError):
                    sub_path.parent.rmdir()
            elif old_bytes is not None:
                sub_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                write_file(sub_path, old_bytes)
        except (OSError, ValueError):
            ok = False
    return ok


def _validate_envelope(
    payload: Mapping[str, object], snapshot: SpecialistDreamSnapshot
) -> list[object] | str:
    if payload.get("bot") != snapshot.bot_id:
        return "bot_mismatch"
    if payload.get("scope") != snapshot.scope:
        return "scope_mismatch"
    if payload.get("expected_methods_sha") != snapshot.methods_sha:
        return "expected_methods_sha_mismatch"
    if payload.get("expected_logs_sha") != snapshot.project_logs_sha:
        return "expected_logs_sha_mismatch"
    if (
        "digests" in payload
        and payload["digests"] is not None
        and not isinstance(payload["digests"], list)
    ):
        return "invalid_digests_type"
    if (
        "digest" in payload
        and payload["digest"] is not None
        and not isinstance(payload["digest"], str)
    ):
        return "invalid_digest_type"
    raw_proposals = payload.get("proposals")
    return (
        cast(list[object], raw_proposals)
        if isinstance(raw_proposals, list)
        else "missing_proposals"
    )


def _build_outcome_result(
    *,
    bot_id: str,
    scope: str,
    day: str,
    run_id: str,
    changed: bool,
    counts: tuple[int, int, int, int, int],
    rejected: Sequence[str],
    consumed_ids: tuple[str, ...],
    new_methods_sha: str,
) -> SpecialistDreamResult:
    promoted, retracted, replaced, duplicates, kept_in_log = counts
    if changed:
        summary = (
            f"completed: promoted={promoted} replaced={replaced} retracted={retracted} "
            f"duplicates={duplicates} kept_in_log={kept_in_log} rejected={len(rejected)} "
            f"(scope={scope})"
        )
        status: DreamStatus = "completed"
    else:
        summary = (
            f"skipped: no_changes duplicates={duplicates} "
            f"kept_in_log={kept_in_log} rejected={len(rejected)} (scope={scope})"
        )
        status = "skipped"
    return SpecialistDreamResult(
        status=status,
        summary=summary,
        bot_id=bot_id,
        scope=scope,
        day=day,
        promoted=promoted,
        retracted=retracted,
        replaced=replaced,
        duplicates=duplicates,
        kept_in_log=kept_in_log,
        rejected=len(rejected),
        consumed_sources=consumed_ids,
        new_methods_sha=new_methods_sha,
        rejected_reasons=tuple(rejected),
        run_id=run_id,
    )


def _apply_and_commit_locked(
    *,
    bot: BotConfig,
    home: Path,
    snap: SpecialistDreamSnapshot,
    payload: Mapping[str, object],
    raw_proposals: Sequence[object],
    run_id: str,
    root_data: Path,
    when: datetime,
    fault_hook: Callable[[str], None] | None,
    lang: DreamLang = DEFAULT_DREAM_LANG,
) -> tuple[SpecialistDreamResult, _RunAudit | None]:
    had_pending, recovered = _reconcile_locked(bot, snap.scope, home, root_data, when, lang=lang)
    if recovered is not None:
        return recovered, None
    methods_bytes = _read_bytes(resolve_within_dir(home, METHODS_FILE))
    methods_sha = _sha256(methods_bytes)
    disk_obs = read_project_observations(bot, snap.scope)
    state_sha, state = _load_state(root_data, bot.id)
    if methods_sha != snap.methods_sha or _logs_fingerprint(disk_obs) != snap.project_logs_sha:
        return (
            _status_result(
                "conflict",
                "concurrent_modification",
                bot_id=bot.id,
                scope=snap.scope,
                day=snap.day,
                run_id=run_id,
            ),
            None,
        )
    if not had_pending and state_sha != snap.state_sha:
        return (
            _status_result(
                "conflict",
                "concurrent_state_change",
                bot_id=bot.id,
                scope=snap.scope,
                day=snap.day,
                run_id=run_id,
            ),
            None,
        )
    consumed = _consumed_map(state, snap.scope)
    still_pending = [
        ref for ref in snap.pending_sources if consumed.get(ref.fact_id, {}).get("sha") != ref.sha
    ]
    if not still_pending:
        return (
            SpecialistDreamResult(
                status="skipped",
                summary=f"skipped: no_pending_sources (scope={snap.scope})",
                bot_id=bot.id,
                scope=snap.scope,
                day=snap.day,
                new_methods_sha=methods_sha,
                run_id=run_id,
            ),
            None,
        )
    old_text = (methods_bytes or b"").decode("utf-8")
    subpages = _read_subpages(home)
    if set(subpages) != set(snap.subpage_shas):
        raise ValueError("methods_changed_before_write")
    for name, sha in snap.subpage_shas.items():
        if _sha256(subpages[name]) != sha:
            raise ValueError("methods_changed_before_write")
    disk_methods = _all_method_refs(old_text, subpages)
    projects = list_projects(bot)
    digests = _parse_digests(payload, scope=snap.scope, projects=projects, lang=lang)
    allow_split = len(methods_bytes or b"") > DEFAULT_PROFILE_LIMIT_BYTES or bool(subpages)
    promotes, retracts, splits, kept_in_log, rejected, unapplied = _validate_proposals(
        raw_proposals,
        snapshot=snap,
        disk_obs=disk_obs,
        projects=projects,
        disk_methods=disk_methods,
        home=home,
        allow_split=allow_split,
    )
    promotes, dup_unapplied = _deduplicate_promotes(
        disk_methods, promotes, retracts, when, lang=lang
    )
    promoted = sum(op.target is None for op in promotes)
    replaced = len(promotes) - promoted
    retracted, duplicates = len(retracts), len(dup_unapplied)
    new_text, applied_records = _apply_method_ops(
        old_text,
        [op for op in promotes if not op.target or op.target.page == METHODS_FILE],
        [op for op in retracts if op.target.page == METHODS_FILE],
        when,
        splits=splits,
        lang=lang,
    )
    updates = _plan_subpages(subpages, promotes, retracts, splits, applied_records, when, lang=lang)
    all_unapplied = [*unapplied, *dup_unapplied]
    consume_facts = {
        ref.fact_id: {"source": ref.source, "sha": ref.sha, "day": snap.day}
        for ref in still_pending
    }
    consumed_ids = tuple(f"{ref.fact_id}@{ref.source}" for ref in still_pending)
    audit_files: list[dict[str, str | None]] = [
        {"file": METHODS_FILE, "before": text_sha(old_text), "after": text_sha(new_text)}
    ]
    if new_text != old_text or updates:
        sub_history: list[tuple[str, str, str]] = []
        for page, body in updates.items():
            before = subpages.get(page)
            sub_history.append((f"bots/{bot.id}/{page}", (before or b"").decode("utf-8"), body))
            audit_files.append(
                {
                    "file": page,
                    "before": _sha256(before) if before is not None else None,
                    "after": text_sha(body),
                }
            )
        final_sha = _commit_methods_with_checkpoint(
            bot=bot,
            scope=snap.scope,
            day=snap.day,
            run_id=run_id,
            home=home,
            data_root=root_data,
            state=state,
            old_bytes=methods_bytes,
            old_text=old_text,
            new_text=new_text,
            consume_facts=consume_facts,
            when=when,
            before_write_hook=fault_hook,
            applied_records=applied_records,
            audit_files=audit_files,
            sub_history=sub_history,
            subpages=subpages,
            updates=updates,
        )
        by = f"dream:{snap.day}:{snap.scope}"
        for rel_file, sub_old, sub_new in sub_history:
            sub_added, sub_removed = _line_diff(sub_old, sub_new)
            if (sub_added or sub_removed) and not _history_has_entry(
                root_data, bot.id, by=by, file=rel_file, added=sub_added, removed=sub_removed
            ):
                record_bot_change(
                    root_data, bot.id, by=by, file=rel_file, old=sub_old, new=sub_new, now=when
                )
        result = _build_outcome_result(
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            run_id=run_id,
            changed=True,
            counts=(promoted, retracted, replaced, duplicates, kept_in_log),
            rejected=rejected,
            consumed_ids=consumed_ids,
            new_methods_sha=final_sha,
        )
        if len(new_text.encode("utf-8")) > DEFAULT_PROFILE_LIMIT_BYTES:
            result = SpecialistDreamResult(
                status=result.status,
                summary=(
                    f"{result.summary} [warn:methods.md={len(new_text.encode('utf-8'))}B>"
                    f"{DEFAULT_PROFILE_LIMIT_BYTES}B]"
                ),
                bot_id=result.bot_id,
                scope=result.scope,
                day=result.day,
                promoted=result.promoted,
                retracted=result.retracted,
                replaced=result.replaced,
                duplicates=result.duplicates,
                kept_in_log=result.kept_in_log,
                rejected=result.rejected,
                consumed_sources=result.consumed_sources,
                recovered=result.recovered,
                new_methods_sha=result.new_methods_sha,
                rejected_reasons=result.rejected_reasons,
                run_id=result.run_id,
            )
        _write_specialist_run_record(
            root_data,
            run_id=result.run_id or run_id,
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            when=when,
            status=result.status,
            summary=result.summary,
            sources=result.consumed_sources or consumed_ids,
            digests=digests,
            applied=applied_records,
            unapplied=all_unapplied,
            files=audit_files,
        )
        _mark_consumed(state, snap.scope, consume_facts)
        cast(dict[str, object], state.setdefault("pending_commits", {})).pop(snap.scope, None)
        _save_state(root_data, bot.id, state)
        return result, None
    _mark_consumed(state, snap.scope, consume_facts)
    _save_state(root_data, bot.id, state)
    final_sha = methods_sha
    result = _build_outcome_result(
        bot_id=bot.id,
        scope=snap.scope,
        day=snap.day,
        run_id=run_id,
        changed=False,
        counts=(promoted, retracted, replaced, duplicates, kept_in_log),
        rejected=rejected,
        consumed_ids=consumed_ids,
        new_methods_sha=final_sha,
    )
    if len(new_text.encode("utf-8")) > DEFAULT_PROFILE_LIMIT_BYTES:
        result = SpecialistDreamResult(
            status=result.status,
            summary=(
                f"{result.summary} [warn:methods.md={len(new_text.encode('utf-8'))}B>"
                f"{DEFAULT_PROFILE_LIMIT_BYTES}B]"
            ),
            bot_id=result.bot_id,
            scope=result.scope,
            day=result.day,
            promoted=result.promoted,
            retracted=result.retracted,
            replaced=result.replaced,
            duplicates=result.duplicates,
            kept_in_log=result.kept_in_log,
            rejected=result.rejected,
            consumed_sources=result.consumed_sources,
            recovered=result.recovered,
            new_methods_sha=result.new_methods_sha,
            rejected_reasons=result.rejected_reasons,
            run_id=result.run_id,
        )
    audit = _RunAudit(
        digests=digests,
        applied=applied_records,
        unapplied=all_unapplied,
        files=audit_files,
    )
    return result, audit


def finish_specialist_dream(
    bot: BotConfig,
    prepared: PreparedSpecialistDream,
    model_output: str | Mapping[str, object],
    *,
    data_root: Path | None = None,
    lang: DreamLang | None = None,
    now: datetime | None = None,
    _fault_hook: Callable[[str], None] | None = None,
) -> SpecialistDreamResult:
    """Verify model proposals against `prepared.snapshot` and commit under lock on the server."""
    eff_lang = prepared.lang if lang is None else normalize_dream_lang(lang)
    snap = prepared.snapshot
    _check_day(snap.day)
    _check_scope(snap.scope)
    if _is_preview():
        return _status_result(
            "failed", "preview_disabled", bot_id=snap.bot_id, scope=snap.scope, day=snap.day
        )
    if bot.id != prepared.bot_id or bot.id != snap.bot_id or prepared.scope != snap.scope:
        return _status_result(
            "failed",
            "identity_or_scope_mismatch",
            bot_id=snap.bot_id,
            scope=snap.scope,
            day=snap.day,
        )
    root_data = data_root if data_root is not None else app_data_root()
    when = _now(now)
    run_id = _new_run_id(bot.id, snap.day)
    pending_source_ids = [f"{ref.fact_id}@{ref.source}" for ref in snap.pending_sources]
    try:
        home = _ensure_eligible_bot(bot, root_data)
    except BotAssetsBlocked:
        return _status_result(
            "conflict", "bot_assets_blocked", bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    except ValueError:
        return _status_result(
            "failed", "ineligible_bot", bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    try:
        payload = _parse_model_payload(model_output)
    except ValueError:
        failed = _status_result(
            "failed",
            "invalid_model_json",
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            run_id=run_id,
        )
        _write_specialist_run_record(
            root_data,
            run_id=run_id,
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            when=when,
            status=failed.status,
            summary=failed.summary,
            sources=pending_source_ids,
            digests=[],
            applied=[],
            unapplied=[],
            files=[],
        )
        return failed
    raw_proposals = _validate_envelope(payload, snap)
    if isinstance(raw_proposals, str):
        failed = _status_result(
            "failed", raw_proposals, bot_id=bot.id, scope=snap.scope, day=snap.day, run_id=run_id
        )
        _write_specialist_run_record(
            root_data,
            run_id=run_id,
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            when=when,
            status=failed.status,
            summary=failed.summary,
            sources=pending_source_ids,
            digests=[],
            applied=[],
            unapplied=[],
            files=[],
        )
        return failed
    if fmt_err := _check_proposals_format(raw_proposals):
        failed = _status_result(
            "failed",
            f"invalid_proposal_format:{fmt_err}",
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            run_id=run_id,
        )
        _write_specialist_run_record(
            root_data,
            run_id=run_id,
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            when=when,
            status=failed.status,
            summary=failed.summary,
            sources=pending_source_ids,
            digests=[],
            applied=[],
            unapplied=[
                {
                    "page": METHODS_FILE,
                    "action": "format_check",
                    "old_text": None,
                    "new_text": None,
                    "reason": "",
                    "refs": [],
                    "adoptable": False,
                    "reject_reason": fmt_err,
                }
            ],
            files=[],
        )
        return failed
    audit: _RunAudit | None = None
    try:
        with bot_assets_fence(root_data, bot), bot_dir_lock(home, root_data):
            result, audit = _apply_and_commit_locked(
                bot=bot,
                home=home,
                snap=snap,
                payload=payload,
                raw_proposals=raw_proposals,
                run_id=run_id,
                root_data=root_data,
                when=when,
                fault_hook=_fault_hook,
                lang=eff_lang,
            )
    except BotAssetsBlocked:
        result = _status_result(
            "conflict", "bot_assets_blocked", bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    except TimeoutError:
        result = _status_result(
            "conflict", "lock_timeout", bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    except ValueError as exc:
        if str(exc) != "methods_changed_before_write":
            raise
        result = _status_result(
            "conflict", "concurrent_modification", bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    if audit is not None:
        _write_specialist_run_record(
            root_data,
            run_id=result.run_id or run_id,
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            when=when,
            status=result.status,
            summary=result.summary,
            sources=result.consumed_sources or pending_source_ids,
            digests=audit.digests,
            applied=audit.applied,
            unapplied=audit.unapplied,
            files=audit.files,
        )
    if result.status in ("completed", "skipped"):
        append_specialist_diary(root_data, snap.day, result)
    return result


def format_specialist_diary_line(result: SpecialistDreamResult) -> str:
    """Format one shared-diary line for a specialist run (scope, source ids, outcome only)."""
    sources = ",".join(result.consumed_sources) if result.consumed_sources else "none"
    recovered = " recovered=1" if result.recovered else ""
    return (
        f"- [specialist:{result.bot_id}] [scope:{result.scope}] [sources:{sources}] "
        f"status={result.status} promoted={result.promoted} replaced={result.replaced} "
        f"retracted={result.retracted} duplicates={result.duplicates} "
        f"kept_in_log={result.kept_in_log} rejected={result.rejected}{recovered}"
    )


def append_specialist_diary(
    data_root: Path, day: str, result: SpecialistDreamResult
) -> Path | None:
    """Append a non-leaking specialist entry to `<data_root>/dreams/<day>.md` (idempotent)."""
    _check_day(day)
    if _is_preview():
        return None
    line = format_specialist_diary_line(result)
    path = resolve_within_dir(data_root, DREAMS_DIR, f"{day}.md")
    with bot_memory_lock(DIARY_LOCK_KEY, data_root):
        existing = (_read_bytes(path) or b"").decode("utf-8", "ignore")
        if line in existing.splitlines():
            return path
        updated = (
            existing + ("\n" if existing and not existing.endswith("\n") else "") + line + "\n"
        )
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_file(path, updated.encode("utf-8"))
    return path


def _match_before_sha(restored: str, expected_before: str) -> str | None:
    """Match restored LF text against `expected_before`, preserving original CRLF or missing
    trailing newline if that was the exact pre-dream file content."""
    lf = restored.replace("\r\n", "\n")
    candidates = [lf]
    if lf.endswith("\n"):
        candidates.append(lf[:-1])
    crlf = lf.replace("\n", "\r\n")
    candidates.append(crlf)
    if crlf.endswith("\r\n"):
        candidates.append(crlf[:-2])
    for candidate in candidates:
        if text_sha(candidate) == expected_before:
            return candidate
    return None


def _prune_empty_created_sections(lines: list[str], sections: Sequence[tuple[str, bool]]) -> None:
    """Remove newly-created section headings that became empty, bottom-up, skipping blank
    separator lines when checking for remaining content."""
    located: list[tuple[int, bool]] = []
    seen_headings: set[str] = set()
    for section, added_blank in sections:
        heading = f"## {section.strip()}"
        if heading in seen_headings:
            continue
        seen_headings.add(heading)
        idx = next((i for i, row in enumerate(lines) if row.strip() == heading), None)
        if idx is not None:
            located.append((idx, added_blank))
    for idx, added_blank in sorted(located, key=lambda pair: -pair[0]):
        next_non_blank = next((i for i in range(idx + 1, len(lines)) if lines[i].strip()), None)
        next_has_content = next_non_blank is not None and not _is_heading_boundary(
            lines, next_non_blank
        )
        if not next_has_content:
            del lines[idx]
            if added_blank and idx > 0 and not lines[idx - 1].strip():
                del lines[idx - 1]


def _revert_methods_ops(text: str, ops: Sequence[Mapping[str, object]]) -> str | None:
    lines = text.splitlines()
    promote_ops = [op for op in ops if op.get("action") == "promote"]
    replace_ops = [op for op in ops if op.get("action") == "replace"]
    retract_ops = [op for op in ops if op.get("action") == "retract"]
    split_ops = [op for op in ops if op.get("action") == "split"]
    created_sections: list[tuple[str, bool]] = []

    for op in reversed(promote_ops):
        new_text = op.get("new_text")
        if not isinstance(new_text, str):
            return None
        hits = [i for i, line in enumerate(lines) if line == new_text]
        if len(hits) != 1:
            return None
        del lines[hits[0]]
        if isinstance(sec := op.get("created_section"), str) and sec.strip():
            created_sections.append((sec.strip(), op.get("created_section_blank") is not False))

    moved_replaces: list[tuple[int | None, str]] = []
    for op in reversed(replace_ops):
        old_text, new_text = op.get("old_text"), op.get("new_text")
        if not isinstance(old_text, str) or not isinstance(new_text, str):
            return None
        prev = op.get("prev_line")
        prev_int = (
            prev if isinstance(prev, int) and not isinstance(prev, bool) and prev >= 1 else None
        )
        if prev_int is not None and prev_int <= len(lines) and lines[prev_int - 1] == new_text:
            idx = prev_int - 1
        else:
            hits = [i for i, line in enumerate(lines) if line == new_text]
            if len(hits) != 1:
                return None
            idx = hits[0]
        if prev_int is None or idx == prev_int - 1:
            lines[idx] = old_text
        else:
            del lines[idx]
            if isinstance(sec := op.get("created_section"), str) and sec.strip():
                created_sections.append((sec.strip(), op.get("created_section_blank") is not False))
            moved_replaces.append((prev_int, old_text))

    for op in reversed(split_ops):
        index_line = op.get("index_line")
        prev_index_line = op.get("prev_index_line")
        if not isinstance(index_line, str):
            return None
        idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i] == index_line), None)
        if idx is None:
            return None
        if isinstance(prev_index_line, str):
            lines[idx] = prev_index_line
        else:
            del lines[idx]
            if idx > 0 and lines[idx - 1].strip() in _SUBPAGE_HEADINGS.values():
                has_more = idx < len(lines) and lines[idx].lstrip().startswith("- ")
                if not has_more:
                    del lines[idx - 1]
                    should_drop_blank = op.get("index_blank") is not False
                    if (
                        should_drop_blank
                        and idx - 1 > 0
                        and not lines[idx - 2].strip()
                        and idx - 1 == len(lines)
                    ):
                        del lines[idx - 2]

    if created_sections:
        _prune_empty_created_sections(lines, created_sections)

    to_insert: list[tuple[int | None, str]] = list(moved_replaces)
    for op in retract_ops:
        old_text = op.get("old_text")
        if not isinstance(old_text, str):
            return None
        prev = op.get("prev_line")
        prev_int = (
            prev if isinstance(prev, int) and not isinstance(prev, bool) and prev >= 1 else None
        )
        to_insert.append((prev_int, old_text))
    for op in split_ops:
        moved = op.get("moved_lines")
        prevs = op.get("prev_lines")
        moved_list = cast(list[object], moved)
        prevs_list = cast(list[object], prevs)
        if (
            not isinstance(moved, list)
            or not isinstance(prevs, list)
            or len(moved_list) != len(prevs_list)
        ):
            return None
        for line, prev in zip(moved_list, prevs_list, strict=True):
            if not isinstance(line, str) or not isinstance(prev, int) or isinstance(prev, bool):
                return None
            to_insert.append((prev, line))

    to_insert.sort(key=lambda pair: (0, pair[0]) if pair[0] is not None else (1, 0))
    for prev_int, old_text in to_insert:
        idx = min(prev_int - 1, len(lines)) if prev_int is not None else len(lines)
        lines.insert(idx, old_text)

    return join_preserving_eol(lines, text)


def _revert_methods_subpage(text: str, op: Mapping[str, object]) -> tuple[str | None, bool] | None:
    raw_to_remove = (
        op.get("added_to_subpage") if "added_to_subpage" in op else op.get("moved_lines")
    )
    if not isinstance(raw_to_remove, list):
        return None
    if "added_to_subpage" not in op and not raw_to_remove:
        return None
    lines = text.splitlines()
    for item in reversed(cast(list[object], raw_to_remove)):
        if not isinstance(item, str):
            return None
        hits = [i for i, line in enumerate(lines) if line == item]
        if len(hits) != 1:
            return None
        del lines[hits[0]]
    if op.get("subpage_created") is True:
        body_start = frontmatter_line_count(text)
        if not any(line.strip() for line in lines[body_start:]):
            return None, True
    return join_preserving_eol(lines, text), False


class _SpecialistUndoConflict(Exception):
    pass


def undo_specialist_dream(
    *,
    data_root: Path,
    run_id: str,
    lang: DreamLang = DEFAULT_DREAM_LANG,
    now: datetime | None = None,
) -> dict[str, str]:
    """Safely undo one specialist dream run's `methods.md` and subpage edits without un-consuming observations."""
    eff_lang = normalize_dream_lang(lang)
    if _is_preview():
        raise ValueError("Preview builds never undo specialist dreaming")
    record = read_run_record(data_root, run_id, lang=eff_lang)
    bot_id = record.get("bot")
    if not isinstance(bot_id, str) or not bot_id.strip():
        raise ValueError(
            {
                "zh": "该运行记录不是专业员工整理记录",
                "en": "This run record is not a specialist dream run",
            }[eff_lang]
        )
    if record.get("undone") is True:
        return {
            "status": "conflict",
            "summary": {
                "zh": "该次员工整理已经撤销过了。",
                "en": "This specialist dream run has already been undone.",
            }[eff_lang],
        }
    raw_applied = record.get("applied")
    raw_files = record.get("files")
    if (
        not isinstance(raw_applied, list)
        or not raw_applied
        or not isinstance(raw_files, list)
        or not raw_files
    ):
        return {
            "status": "conflict",
            "summary": {
                "zh": "该次员工整理没有可撤销的改动。",
                "en": "This specialist dream run has no changes to undo.",
            }[eff_lang],
        }

    expected_files: dict[str, str] = {}
    expected_before: dict[str, str | None] = {}
    for raw_file in cast(list[object], raw_files):
        if not isinstance(raw_file, dict):
            raise ValueError(
                {
                    "zh": "运行记录 files 字段格式不对",
                    "en": "Invalid files field format in run record",
                }[eff_lang]
            )
        entry = cast(dict[str, object], raw_file)
        rel_path, expected_after = entry.get("file"), entry.get("after")
        before_sha = entry.get("before")
        if not isinstance(rel_path, str) or not isinstance(expected_after, str):
            raise ValueError(
                {
                    "zh": "运行记录 files 字段缺少 file 或 after",
                    "en": "Run record files entry is missing file or after",
                }[eff_lang]
            )
        expected_files[rel_path] = expected_after
        expected_before[rel_path] = before_sha if isinstance(before_sha, str) else None
    if METHODS_FILE not in expected_files:
        raise ValueError(
            {
                "zh": "运行记录缺少 methods.md 版本摘要",
                "en": "Run record is missing methods.md version digest",
            }[eff_lang]
        )

    doc = read_bots(data_root)
    bot = next((b for b in (doc.bots if doc is not None else ()) if b.id == bot_id), None)
    if bot is None:
        raise ValueError(
            {"zh": f"未找到专业员工：{bot_id}", "en": f"Specialist not found: {bot_id}"}[eff_lang]
        )

    when = _now(now)
    try:
        home = _ensure_eligible_bot(bot, data_root)
        with bot_assets_fence(data_root, bot), bot_dir_lock(home, data_root):
            current_texts: dict[str, str] = {}
            for rel_path, expected_after in expected_files.items():
                if rel_path != METHODS_FILE and not (
                    rel_path.startswith("methods/")
                    and _is_method_page_name(rel_path.removeprefix("methods/"))
                ):
                    raise ValueError(
                        {
                            "zh": f"运行记录包含非法路径：{rel_path}",
                            "en": f"Run record contains an invalid path: {rel_path}",
                        }[eff_lang]
                    )
                file_path = resolve_within_dir(home, rel_path)
                cur_bytes = _read_bytes(file_path)
                cur_text = (cur_bytes or b"").decode("utf-8")
                if (rel_path != METHODS_FILE and cur_bytes is None) or text_sha(
                    cur_text
                ) != expected_after:
                    return {
                        "status": "conflict",
                        "summary": {
                            "zh": f"{rel_path} 在做梦后已被修改，已停止撤销。",
                            "en": f"{rel_path} was modified after dreaming; undo stopped.",
                        }[eff_lang],
                    }
                current_texts[rel_path] = cur_text

            ops = [
                cast(dict[str, object], item)
                for item in cast(list[object], raw_applied)
                if isinstance(item, dict)
            ]
            if len(ops) != len(cast(list[object], raw_applied)):
                raise ValueError(
                    {
                        "zh": "运行记录 applied 字段格式不对",
                        "en": "Invalid applied field format in run record",
                    }[eff_lang]
                )
            by_page: dict[str, list[dict[str, object]]] = {}
            for op in ops:
                page = op.get("page", METHODS_FILE)
                if not isinstance(page, str) or page not in expected_files:
                    raise ValueError(
                        {
                            "zh": "运行记录缺少方法页版本摘要",
                            "en": "Run record is missing method page version digest",
                        }[eff_lang]
                    )
                by_page.setdefault(page, []).append(op)
            restored_methods = _revert_methods_ops(
                current_texts[METHODS_FILE], by_page.get(METHODS_FILE, [])
            )
            if restored_methods is None:
                return {
                    "status": "conflict",
                    "summary": {
                        "zh": "methods.md 的改动无法精确还原，已停止撤销。",
                        "en": "Changes in methods.md cannot be restored exactly; undo stopped.",
                    }[eff_lang],
                }
            exp_methods_before = expected_before.get(METHODS_FILE)
            if exp_methods_before is not None:
                matched_methods = _match_before_sha(restored_methods, exp_methods_before)
                if matched_methods is None:
                    return {
                        "status": "conflict",
                        "summary": {
                            "zh": "methods.md 还原结果与做梦前版本不一致，已停止撤销。",
                            "en": (
                                "Restored methods.md does not match the pre-dream version; undo stopped."
                            ),
                        }[eff_lang],
                    }
                restored_methods = matched_methods

            sub_working: dict[str, str | None] = {}
            sub_order: list[str] = []
            for op in reversed([o for o in ops if o.get("action") == "split"]):
                subpage = op.get("subpage")
                if not isinstance(subpage, str) or subpage not in current_texts:
                    return {
                        "status": "conflict",
                        "summary": {
                            "zh": "拆页记录缺少子页版本摘要，已停止撤销。",
                            "en": "Split record is missing subpage version digest; undo stopped.",
                        }[eff_lang],
                    }
                if subpage not in sub_working:
                    sub_working[subpage] = current_texts[subpage]
                    sub_order.append(subpage)
                cur_sub = sub_working[subpage]
                if cur_sub is None:
                    return {
                        "status": "conflict",
                        "summary": {
                            "zh": f"{subpage} 的搬迁行无法精确还原，已停止撤销。",
                            "en": (
                                f"Moved lines in {subpage} cannot be restored exactly; undo stopped."
                            ),
                        }[eff_lang],
                    }
                sub_reverted = _revert_methods_subpage(cur_sub, op)
                if sub_reverted is None:
                    return {
                        "status": "conflict",
                        "summary": {
                            "zh": f"{subpage} 的搬迁行无法精确还原，已停止撤销。",
                            "en": (
                                f"Moved lines in {subpage} cannot be restored exactly; undo stopped."
                            ),
                        }[eff_lang],
                    }
                sub_restored, should_delete = sub_reverted
                sub_working[subpage] = None if should_delete else sub_restored

            for page, edits in by_page.items():
                if page == METHODS_FILE:
                    continue
                cur = sub_working.get(page, current_texts[page])
                restored = _revert_methods_ops(cur, edits) if cur is not None else None
                if restored is None:
                    return {
                        "status": "conflict",
                        "summary": {
                            "zh": f"{page} 无法精确还原，已停止撤销。",
                            "en": f"{page} cannot be restored exactly; undo stopped.",
                        }[eff_lang],
                    }
                if page not in sub_working:
                    sub_order.append(page)
                sub_working[page] = restored
            sub_plans: list[tuple[str, str, str | None, bool]] = []
            for subpage in sub_order:
                final_sub = sub_working[subpage]
                should_delete = final_sub is None
                exp_sub_before = expected_before.get(subpage)
                if should_delete and exp_sub_before is not None:
                    return {
                        "status": "conflict",
                        "summary": {
                            "zh": f"{subpage} 还原结果与做梦前版本不一致，已停止撤销。",
                            "en": (
                                f"Restored {subpage} does not match the pre-dream version; undo stopped."
                            ),
                        }[eff_lang],
                    }
                if not should_delete and exp_sub_before is not None:
                    matched_sub = _match_before_sha(cast(str, final_sub), exp_sub_before)
                    if matched_sub is None:
                        return {
                            "status": "conflict",
                            "summary": {
                                "zh": f"{subpage} 还原结果与做梦前版本不一致，已停止撤销。",
                                "en": (
                                    f"Restored {subpage} does not match the pre-dream version; undo stopped."
                                ),
                            }[eff_lang],
                        }
                    final_sub = matched_sub
                sub_plans.append((subpage, current_texts[subpage], final_sub, should_delete))

            write_steps: list[tuple[str, str, str | None, bool, str]] = [
                (
                    METHODS_FILE,
                    current_texts[METHODS_FILE],
                    restored_methods,
                    False,
                    expected_files[METHODS_FILE],
                ),
                *[
                    (subpage, sub_cur, sub_restored, should_delete, expected_files[subpage])
                    for subpage, sub_cur, sub_restored, should_delete in sub_plans
                ],
            ]
            if METHODS_FILE not in by_page:
                write_steps.pop(0)
            written_backups: list[tuple[str, bytes, bytes | None]] = []
            try:
                for rel_path, _cur, restored, should_delete, expected_after in write_steps:
                    file_path = resolve_within_dir(home, rel_path)
                    live_bytes = _read_bytes(file_path)
                    live_text = (live_bytes or b"").decode("utf-8")
                    if text_sha(live_text) != expected_after:
                        raise _SpecialistUndoConflict(
                            {
                                "zh": f"{rel_path} 在撤销期间已被修改，已中止并回滚本次撤销。",
                                "en": (
                                    f"{rel_path} was modified during undo; aborted and rolled back."
                                ),
                            }[eff_lang]
                        )
                    written_bytes: bytes | None = (
                        None if should_delete else cast(str, restored).encode("utf-8")
                    )
                    if should_delete:
                        file_path.unlink(missing_ok=True)
                        with suppress(OSError):
                            file_path.parent.rmdir()
                    else:
                        write_file(file_path, cast(bytes, written_bytes))
                    if live_bytes is not None:
                        written_backups.append((rel_path, live_bytes, written_bytes))
            except BaseException as exc:
                for rel_path, backup_bytes, expected_written in reversed(written_backups):
                    with suppress(OSError, ValueError):
                        backup_path = resolve_within_dir(home, rel_path)
                        still_ours = (
                            not backup_path.exists()
                            if expected_written is None
                            else (_read_bytes(backup_path) == expected_written)
                        )
                        if still_ours:
                            backup_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                            write_file(backup_path, backup_bytes)
                if isinstance(exc, _SpecialistUndoConflict):
                    return {"status": "conflict", "summary": str(exc)}
                raise

            for rel_path, cur_text, restored, _should_delete, _exp in write_steps:
                record_bot_change(
                    data_root,
                    bot.id,
                    by=f"dream-undo:{run_id}",
                    file=PurePosixPath("bots", bot.id, rel_path).as_posix(),
                    old=cur_text,
                    new=restored or "",
                    now=when,
                )
            record["undone"] = True
            record["undone_at"] = _iso(when)
            write_run_record(data_root, record, lang=eff_lang)
    except BotAssetsBlocked as exc:
        return {"status": "conflict", "summary": str(exc)}
    except TimeoutError:
        return {
            "status": "conflict",
            "summary": {
                "zh": f"员工 {bot.id} 目录锁超时，未撤销。",
                "en": f"Specialist {bot.id} directory lock timed out; undo skipped.",
            }[eff_lang],
        }
    return {
        "status": "completed",
        "summary": {
            "zh": f"已撤销员工 {bot.name or bot.id} 的本次整理。",
            "en": f"Undid dream run for specialist {bot.name or bot.id}.",
        }[eff_lang],
    }
