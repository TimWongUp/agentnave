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
import importlib
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import Literal, NotRequired, Protocol, TypedDict, cast
from uuid import uuid4

from agentnave import bot_memory
from agentnave.bot_memory import bot_dir_lock, bot_memory_lock, sanitize_memory_text
from agentnave.bots import STEWARD_BOT_ID, BotConfig, read_bots, resolve_within_dir
from agentnave.dream_ledger import prune_old_records, read_run_record, text_sha, write_run_record
from agentnave.members import data_root as app_data_root
from agentnave.memory import HISTORY_DIR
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
type _FenceFn = Callable[[Path, BotConfig | None], AbstractContextManager[None]]


class SpecialistDreamItem(TypedDict):
    bot: str
    scope: str


class _ProjectInfo(TypedDict):
    key: str
    identity: str
    root: str


class _Observation(TypedDict):
    date: str
    fact_id: str
    source: str
    text: str
    file: str


class _Method(TypedDict):
    date: str
    method_id: str
    sources: list[str]
    evidence: str
    text: str
    section: NotRequired[str]


class _BotProjectsAPI(Protocol):
    def list_projects(self, bot: BotConfig) -> list[_ProjectInfo]: ...
    def read_project_observations(self, bot: BotConfig, key: str) -> list[_Observation]: ...
    def read_methods(self, bot: BotConfig) -> tuple[str, list[_Method]]: ...


class _BotRootsAPI(Protocol):
    BotAssetsBlocked: type[ValueError]

    def ensure_no_bots_migration(self, data_root: Path, *, action: str) -> None: ...
    def verify_bot_home(self, bot: BotConfig, data_root: Path) -> Path: ...


class _RecordBotChangeFn(Protocol):
    def __call__(
        self,
        data_root: Path,
        bot_id: str,
        *,
        by: str,
        file: str,
        old: str,
        new: str,
        now: datetime | None = None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class _Phase4Deps:
    projects: _BotProjectsAPI
    roots: _BotRootsAPI
    assets_fence: _FenceFn
    record_bot_change: _RecordBotChangeFn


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
    """Immutable reference to one existing method line in `methods.md` for this round."""

    ref: str
    line_index: int
    raw_line: str
    text: str
    date: str
    section: str
    method_id: str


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
    known_method_ids: tuple[str, ...]
    known_methods: tuple[MethodRef, ...] = ()
    has_pending_recovery: bool = False


@dataclass(frozen=True, slots=True)
class PreparedSpecialistDream:
    """Independent-context prompt and version snapshot for one `(bot, scope)` dream run."""

    bot_id: str
    scope: str
    day: str
    prompt: str
    snapshot: SpecialistDreamSnapshot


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

    def to_wire(self) -> dict[str, str]:
        return {"status": self.status, "summary": self.summary}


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
class _RunAudit:
    digests: list[dict[str, str]]
    applied: list[dict[str, object]]
    unapplied: list[dict[str, object]]
    files: list[dict[str, str]]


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


def _load_phase4() -> _Phase4Deps:
    try:
        projects = cast(_BotProjectsAPI, importlib.import_module("agentnave.bot_projects"))
        roots = cast(_BotRootsAPI, importlib.import_module("agentnave.bot_roots"))
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "Specialist dreaming requires Phase 4 modules (bot_projects, bot_roots)."
        ) from exc
    fence = cast(_FenceFn | None, getattr(bot_memory, "bot_assets_fence", None))
    recorder = cast(_RecordBotChangeFn | None, getattr(bot_memory, "record_bot_change", None))
    if fence is None or recorder is None:
        raise RuntimeError("Specialist dreaming requires Phase 4 bot_memory helpers.")
    return _Phase4Deps(
        projects=projects, roots=roots, assets_fence=fence, record_bot_change=recorder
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


def _parse_method_refs(body: str) -> tuple[MethodRef, ...]:
    """Parse both legacy and natural Markdown methods with 0-based line indices and M01.. refs."""
    found: list[MethodRef] = []
    section = ""
    for idx, raw_line in enumerate(body.splitlines()):
        line = raw_line.rstrip("\r")
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if line.startswith("# "):
            section = ""
            continue
        if match := _LEGACY_METHOD_LINE.fullmatch(line):
            found.append(
                MethodRef(
                    ref=f"M{len(found) + 1:02d}",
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
                    ref=f"M{len(found) + 1:02d}",
                    line_index=idx,
                    raw_line=line,
                    text=content,
                    date=date_str,
                    section=section,
                    method_id="",
                )
            )
    return tuple(found)


def _observation_sha(item: _Observation) -> str:
    raw = f"{item['date']}|{item['fact_id']}|{item['source']}|{_one_line(item['text'])}"
    return _sha256(raw.encode("utf-8"))


def _logs_fingerprint(observations: Sequence[_Observation]) -> str:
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
    scope: str, observations: Sequence[_Observation], consumed: Mapping[str, Mapping[str, str]]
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


def _ensure_eligible_bot(bot: BotConfig, data_root: Path, deps: _Phase4Deps) -> Path:
    if bot.id == STEWARD_BOT_ID:
        raise ValueError("Steward bot is excluded from specialist dreaming")
    if not _is_scoped_bot(bot):
        raise ValueError(f"Specialist {bot.id!r} does not use v3 project-scoped memory")
    deps.roots.ensure_no_bots_migration(data_root, action="员工做梦")
    return deps.roots.verify_bot_home(bot, data_root)


def list_pending_scopes(bot: BotConfig, *, data_root: Path | None = None) -> list[str]:
    """Opaque project scopes of `bot` that have new unconsumed observations or pending recovery."""
    if _is_preview() or bot.id == STEWARD_BOT_ID or not _is_scoped_bot(bot):
        return []
    deps = _load_phase4()
    root_data = data_root if data_root is not None else app_data_root()
    deps.roots.ensure_no_bots_migration(root_data, action="规划员工做梦")
    deps.roots.verify_bot_home(bot, root_data)
    _, state = _load_state(root_data, bot.id)
    scopes: list[str] = []
    for project in deps.projects.list_projects(bot):
        key = project["key"]
        if _pending_commit_for(state, key) is not None:
            scopes.append(key)
            continue
        observations = deps.projects.read_project_observations(bot, key)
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
    deps = _load_phase4()
    root_data = data_root if data_root is not None else app_data_root()
    deps.roots.ensure_no_bots_migration(root_data, action="规划员工做梦")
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
    for item in methods:
        if item.section and item.section != current_section:
            lines.append(f"### {item.section}")
            current_section = item.section
        suffix = f" [{item.date}]" if item.date else ""
        lines.append(f"- [{item.ref}] {item.text}{suffix}")
    return "\n".join(lines)


def _render_prompt(
    bot: BotConfig,
    scope: str,
    day: str,
    methods_sha: str,
    logs_sha: str,
    methods: Sequence[MethodRef],
    pending_obs: Sequence[_Observation],
) -> str:
    fmt_m = _render_methods_block(methods)
    fmt_p = (
        "\n".join(
            f"- [{o['fact_id']}] [{o['date']}] [src:{o['source']}] {o['text']}" for o in pending_obs
        )
        or "(none)"
    )
    return (
        "你是专业员工经验整理器（仅输出 JSON 建议，严禁直接修改任何文件、通用记忆、用户规则或 Skill）。\n"
        f"目标员工: {bot.id}\n目标范围: {scope}\n本地日期: {day}\n"
        f"expected_methods_sha: {methods_sha}\nexpected_logs_sha: {logs_sha}\n\n"
        "整理规则（ADR-0154）：\n"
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
        "`reason` 与至少 1 条本次新增可信观察 `sources`；同一旧方法本轮最多操作一次。\n\n"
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
        f'"reason":"<自然语言撤回理由>","sources":["{scope}/<fact_id>"]}}\n\n'
        f"## 现有跨项目方法 (methods.md)\n{fmt_m}\n\n"
        f"## 本次新增待处理观察 ({scope})\n{fmt_p}\n"
    )


def prepare_specialist_dream(
    bot: BotConfig, scope: str, *, day: str, data_root: Path | None = None
) -> PreparedSpecialistDream | None:
    """Build an independent-context model prompt and version snapshot for `(bot, scope)`."""
    _check_day(day)
    _check_scope(scope)
    if _is_preview():
        raise ValueError("Preview builds never run specialist dreaming")
    deps = _load_phase4()
    root_data = data_root if data_root is not None else app_data_root()
    home = _ensure_eligible_bot(bot, root_data, deps)
    if scope not in {item["key"] for item in deps.projects.list_projects(bot)}:
        raise ValueError(f"Unknown project scope {scope!r} for specialist {bot.id!r}")

    methods_bytes = _read_bytes(resolve_within_dir(home, METHODS_FILE))
    methods_sha = _sha256(methods_bytes)
    method_refs = _parse_method_refs((methods_bytes or b"").decode("utf-8", "ignore"))
    observations = deps.projects.read_project_observations(bot, scope)
    logs_sha = _logs_fingerprint(observations)
    state_sha, state = _load_state(root_data, bot.id)
    pending_commit = _pending_commit_for(state, scope)
    pending_refs, known_refs = _source_refs(scope, observations, _consumed_map(state, scope))
    if not pending_refs and pending_commit is None:
        return None

    pending_ids = {ref.fact_id for ref in pending_refs}
    prompt = _render_prompt(
        bot,
        scope,
        day,
        methods_sha,
        logs_sha,
        method_refs,
        [obs for obs in observations if obs["fact_id"] in pending_ids],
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
        known_method_ids=tuple(item.method_id or item.ref for item in method_refs),
        known_methods=method_refs,
        has_pending_recovery=pending_commit is not None,
    )
    return PreparedSpecialistDream(bot.id, scope, day, prompt, snapshot)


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


def _reconcile_locked(
    bot: BotConfig,
    scope: str,
    home: Path,
    data_root: Path,
    deps: _Phase4Deps,
    now: datetime,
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

    if current_sha == str(pending.get("methods_before_sha", "")):
        pending_commits.pop(scope, None)
        _save_state(data_root, bot.id, state)
        return True, None

    landed = current_sha == str(pending.get("methods_after_sha", "")) or (
        all(line in current_lines for line in added)
        and all(line not in current_lines for line in removed)
    )
    if not landed:
        return True, _status_result(
            "conflict", "partial_write_diverged", bot_id=bot.id, scope=scope, day=day
        )
    if (added or removed) and not _history_has_entry(
        data_root, bot.id, by=by, file=rel_file, added=added, removed=removed
    ):
        deps.record_bot_change(
            data_root,
            bot.id,
            by=by,
            file=rel_file,
            old=str(pending.get("old_methods", "")),
            new=str(pending.get("new_methods", "")),
            now=now,
        )
    _mark_consumed(state, scope, consume_facts)
    pending_commits.pop(scope, None)
    _save_state(data_root, bot.id, state)
    consumed_ids = tuple(
        f"{fid}@{meta.get('source', '')}" for fid, meta in sorted(consume_facts.items())
    )
    run_id = str(pending.get("run_id") or _new_run_id(bot.id, day))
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
        applied=[],
        unapplied=[],
        files=[
            {
                "file": METHODS_FILE,
                "before": str(pending.get("methods_before_sha", "")),
                "after": current_sha,
            }
        ],
    )
    return True, result


def reconcile_specialist_dream(
    bot: BotConfig,
    scope: str,
    *,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> SpecialistDreamResult | None:
    """Repair an unfinished partial commit for `(bot, scope)` without duplicating history."""
    _check_scope(scope)
    if _is_preview():
        raise ValueError("Preview builds never reconcile specialist dreaming")
    deps = _load_phase4()
    root_data = data_root if data_root is not None else app_data_root()
    home = _ensure_eligible_bot(bot, root_data, deps)
    with deps.assets_fence(root_data, bot), bot_dir_lock(home, root_data):
        return _reconcile_locked(bot, scope, home, root_data, deps, _now(now))[1]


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


def _contains_project_leak(text: str, projects: Sequence[_ProjectInfo]) -> bool:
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
    raw: object, projects: Sequence[_ProjectInfo], *, empty_err: str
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
    payload: Mapping[str, object], *, scope: str, projects: Sequence[_ProjectInfo]
) -> list[dict[str, str]]:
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
                out.append(
                    {"source": src_str, "summary": "（摘要疑似含敏感或项目私有信息，已丢弃）"}
                )
            elif line is not None:
                out.append({"source": src_str, "summary": line[:MAX_DIGEST_CHARS]})
        return out
    raw_single = payload.get("digest")
    if isinstance(raw_single, str) and raw_single.strip():
        line, err = _check_safe_text(raw_single, projects, empty_err="empty_digest")
        if err in ("secret_detected", "project_leak_detected"):
            out.append({"source": scope, "summary": "（摘要疑似含敏感或项目私有信息，已丢弃）"})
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
        elif act == "promote":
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
        elif act == "retract":
            if err := _check_sources_shape(item.get("sources"), required=True):
                return err
            if not _check_optional_str(item, ("target", "method_id", "old_text", "reason")):
                return "invalid_field_type"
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
    item: Mapping[str, object], reject_reason: str, *, action: str | None = None
) -> dict[str, object]:
    redact = reject_reason == "secret_detected"
    act = action or (str(item.get("action", "")).strip() or "unknown")
    return {
        "page": METHODS_FILE,
        "action": act,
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
    disk_by_key: Mapping[tuple[str, str], _Observation],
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
    disk_by_key: Mapping[tuple[str, str], _Observation]
    projects: Sequence[_ProjectInfo]
    methods_by_ref: Mapping[str, MethodRef]
    methods_by_legacy_id: Mapping[str, MethodRef]
    disk_methods_by_line: Mapping[int, MethodRef]
    touched_lines: set[int]


def _matches_exact_method_text(old_text: str, entry: MethodRef) -> bool:
    candidate = old_text.strip()
    accepted = {entry.text.strip(), entry.raw_line.strip()}
    if entry.date:
        accepted.add(f"{entry.text} [{entry.date}]".strip())
        accepted.add(f"- {entry.text} [{entry.date}]".strip())
    return candidate in accepted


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
    disk_entry = ctx.disk_methods_by_line.get(entry.line_index)
    if disk_entry is None or disk_entry.raw_line != entry.raw_line:
        return None, "target_method_changed"
    if isinstance(old_text, str) and old_text.strip():
        if not _matches_exact_method_text(old_text, entry):
            return None, "target_text_mismatch"
    elif not is_legacy:
        return None, "missing_old_text"
    if entry.line_index in ctx.touched_lines:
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

    target_raw = item.get("target") or item.get("replaces") or item.get("replaces_method_id")
    target_ref: MethodRef | None = None
    if isinstance(target_raw, str) and target_raw.strip():
        target_ref, err = _resolve_target_method(target_raw, item.get("old_text"), ctx)
        if err is not None or target_ref is None:
            return err or "unknown_target_method"
        ctx.touched_lines.add(target_ref.line_index)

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
    target_raw = item.get("target") or item.get("method_id")
    if not isinstance(target_raw, str) or not target_raw.strip():
        return "invalid_target_method"
    target_ref, err = _resolve_target_method(target_raw, item.get("old_text"), ctx)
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
    ctx.touched_lines.add(target_ref.line_index)
    out.append(_RetractOp(target_ref, tuple((s, f) for s, f, _ in sources), reason))
    return None


def _validate_proposals(
    proposals: Sequence[object],
    *,
    snapshot: SpecialistDreamSnapshot,
    disk_obs: Sequence[_Observation],
    projects: Sequence[_ProjectInfo],
    disk_methods: Sequence[MethodRef],
) -> tuple[list[_PromoteOp], list[_RetractOp], int, list[str], list[dict[str, object]]]:
    ctx = _ValidationCtx(
        snapshot=snapshot,
        known_by_key={(ref.scope, ref.fact_id): ref for ref in snapshot.known_sources},
        pending_keys={(ref.scope, ref.fact_id) for ref in snapshot.pending_sources},
        disk_by_key={(snapshot.scope, obs["fact_id"]): obs for obs in disk_obs},
        projects=projects,
        methods_by_ref={m.ref: m for m in snapshot.known_methods},
        methods_by_legacy_id={m.method_id: m for m in snapshot.known_methods if m.method_id},
        disk_methods_by_line={m.line_index: m for m in disk_methods},
        touched_lines=set(),
    )
    promotes: list[_PromoteOp] = []
    retracts: list[_RetractOp] = []
    kept_in_log = 0
    rejected: list[str] = []
    unapplied: list[dict[str, object]] = []
    for raw in proposals:
        item = cast(dict[str, object], raw)
        action = str(item.get("action", "")).strip()
        if action == "keep_in_log":
            kept_in_log += 1
        elif action == "promote":
            if err := _validate_promote(item, ctx, promotes):
                rejected.append(err)
                unapplied.append(_unapplied_entry(item, err, action="promote"))
        elif action == "retract":
            if err := _validate_retract(item, ctx, retracts):
                rejected.append(err)
                unapplied.append(_unapplied_entry(item, err, action="retract"))
        else:
            rejected.append("unsupported_action")
            unapplied.append(_unapplied_entry(item, "unsupported_action", action=action))
    return promotes, retracts, kept_in_log, rejected, unapplied


def _format_method_text(text: str, applicability: str) -> str:
    if not applicability or applicability.casefold() in text.casefold():
        return text
    return f"{text}（适用：{applicability}）"


def _insert_under_section(lines: list[str], section: str, new_line_with_nl: str) -> None:
    """Insert a bullet under `## <section>`, creating the section at the end if absent."""
    heading_idx: int | None = None
    for idx, row in enumerate(lines):
        stripped = row.rstrip("\r\n")
        if stripped.startswith("## ") and stripped[3:].strip() == section:
            heading_idx = idx
            break
    if heading_idx is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.append(f"## {section}\n")
        lines.append(new_line_with_nl)
        return
    insert_at = heading_idx + 1
    while insert_at < len(lines):
        stripped = lines[insert_at].rstrip("\r\n")
        if stripped.startswith("## ") or stripped.startswith("# "):
            break
        insert_at += 1
    # Insert before trailing blank lines of the section.
    while insert_at > heading_idx + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    if insert_at > 0 and not lines[insert_at - 1].endswith("\n"):
        lines[insert_at - 1] += "\n"
    lines.insert(insert_at, new_line_with_nl)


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


def _apply_method_ops(
    old_text: str,
    promotes: Sequence[_PromoteOp],
    retracts: Sequence[_RetractOp],
    when: datetime,
) -> tuple[str, int, int, int, int, list[dict[str, object]], list[dict[str, object]]]:
    """Apply validated promote/retract ops without rewriting untouched existing lines."""
    parsed_refs = _parse_method_refs(old_text)
    retract_lines = {op.target.line_index: op for op in retracts}

    existing_norms: dict[int, str] = {
        ref.line_index: _one_line(ref.text).casefold()
        for ref in parsed_refs
        if ref.line_index not in retract_lines
    }

    applied_records: list[dict[str, object]] = []
    dup_unapplied: list[dict[str, object]] = []
    for op in retracts:
        applied_records.append(
            {
                "page": METHODS_FILE,
                "action": "retract",
                "old_text": op.target.raw_line,
                "new_text": None,
                "prev_line": op.target.line_index + 1,
                "reason": op.reason,
                "refs": [f"{s}/{f}" for s, f in op.sources],
            }
        )

    retracted_count = len(retracts)
    promoted_count = replaced_count = duplicates_count = 0
    in_place_replacements: dict[int, str] = {}
    removed_for_move: set[int] = set()
    to_insert: list[tuple[str, str]] = []
    added_norms: set[str] = set()
    day_str = when.date().isoformat()

    for op in promotes:
        full_text = _format_method_text(op.text, op.applicability)
        norm = _one_line(full_text).casefold()
        target_line = op.target.line_index if op.target is not None else None
        other_existing = {val for idx, val in existing_norms.items() if idx != target_line}
        new_bullet = f"- {full_text} [{day_str}]"
        if norm in other_existing or norm in added_norms:
            duplicates_count += 1
            dup_unapplied.append(
                {
                    "page": METHODS_FILE,
                    "action": "replace" if op.target is not None else "promote",
                    "old_text": op.target.raw_line if op.target is not None else None,
                    "new_text": new_bullet,
                    "reason": op.reason,
                    "refs": [f"{s}/{f}" for s, f in op.sources],
                    "adoptable": False,
                    "reject_reason": "duplicate_method",
                }
            )
            continue
        added_norms.add(norm)
        if op.target is not None:
            existing_norms.pop(op.target.line_index, None)
            replaced_count += 1
            if not op.section or op.section == op.target.section:
                in_place_replacements[op.target.line_index] = new_bullet + "\n"
            else:
                removed_for_move.add(op.target.line_index)
                to_insert.append((op.section, new_bullet + "\n"))
            applied_records.append(
                {
                    "page": METHODS_FILE,
                    "action": "replace",
                    "old_text": op.target.raw_line,
                    "new_text": new_bullet,
                    "prev_line": op.target.line_index + 1,
                    "reason": op.reason,
                    "refs": [f"{s}/{f}" for s, f in op.sources],
                }
            )
        else:
            promoted_count += 1
            to_insert.append((op.section, new_bullet + "\n"))
            applied_records.append(
                {
                    "page": METHODS_FILE,
                    "action": "promote",
                    "old_text": None,
                    "new_text": new_bullet,
                    "prev_line": None,
                    "reason": op.reason,
                    "refs": [f"{s}/{f}" for s, f in op.sources],
                }
            )

    lines: list[str] = []
    for idx, row in enumerate(old_text.splitlines(keepends=True)):
        if idx in retract_lines or idx in removed_for_move:
            continue
        if idx in in_place_replacements:
            lines.append(in_place_replacements[idx])
        else:
            lines.append(row)

    for section, bullet_nl in to_insert:
        if section:
            _insert_under_section(lines, section, bullet_nl)
        else:
            _insert_unsectioned(lines, bullet_nl)

    return (
        "".join(lines),
        promoted_count,
        retracted_count,
        replaced_count,
        duplicates_count,
        applied_records,
        dup_unapplied,
    )


def _commit_methods_with_checkpoint(
    *,
    bot: BotConfig,
    scope: str,
    day: str,
    run_id: str,
    home: Path,
    data_root: Path,
    deps: _Phase4Deps,
    state: dict[str, object],
    old_bytes: bytes | None,
    old_text: str,
    new_text: str,
    consume_facts: dict[str, dict[str, str]],
    when: datetime,
    before_write_hook: Callable[[str], None] | None = None,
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
    }
    _save_state(data_root, bot.id, state)
    if _read_bytes(methods_path) != old_bytes:
        pending_commits.pop(scope, None)
        _save_state(data_root, bot.id, state)
        raise ValueError("methods_changed_before_write")
    methods_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(methods_path, new_bytes)
    if before_write_hook is not None:
        before_write_hook("after_methods_write")
    if (added or removed) and not _history_has_entry(
        data_root, bot.id, by=by, file=rel_file, added=added, removed=removed
    ):
        deps.record_bot_change(
            data_root, bot.id, by=by, file=rel_file, old=old_text, new=new_text, now=when
        )
    if before_write_hook is not None:
        before_write_hook("after_history_write")
    _mark_consumed(state, scope, consume_facts)
    pending_commits.pop(scope, None)
    _save_state(data_root, bot.id, state)
    return _sha256(new_bytes)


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
    deps: _Phase4Deps,
    when: datetime,
    fault_hook: Callable[[str], None] | None,
) -> tuple[SpecialistDreamResult, _RunAudit | None]:
    had_pending, recovered = _reconcile_locked(bot, snap.scope, home, root_data, deps, when)
    if recovered is not None:
        return recovered, None
    methods_bytes = _read_bytes(resolve_within_dir(home, METHODS_FILE))
    methods_sha = _sha256(methods_bytes)
    disk_obs = deps.projects.read_project_observations(bot, snap.scope)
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
    disk_methods = _parse_method_refs(old_text)
    projects = deps.projects.list_projects(bot)
    digests = _parse_digests(payload, scope=snap.scope, projects=projects)
    promotes, retracts, kept_in_log, rejected, unapplied = _validate_proposals(
        raw_proposals,
        snapshot=snap,
        disk_obs=disk_obs,
        projects=projects,
        disk_methods=disk_methods,
    )
    (
        new_text,
        promoted,
        retracted,
        replaced,
        duplicates,
        applied_records,
        dup_unapplied,
    ) = _apply_method_ops(old_text, promotes, retracts, when)
    all_unapplied = [*unapplied, *dup_unapplied]
    consume_facts = {
        ref.fact_id: {"source": ref.source, "sha": ref.sha, "day": snap.day}
        for ref in still_pending
    }
    consumed_ids = tuple(f"{ref.fact_id}@{ref.source}" for ref in still_pending)
    if new_text != old_text:
        final_sha = _commit_methods_with_checkpoint(
            bot=bot,
            scope=snap.scope,
            day=snap.day,
            run_id=run_id,
            home=home,
            data_root=root_data,
            deps=deps,
            state=state,
            old_bytes=methods_bytes,
            old_text=old_text,
            new_text=new_text,
            consume_facts=consume_facts,
            when=when,
            before_write_hook=fault_hook,
        )
    else:
        _mark_consumed(state, snap.scope, consume_facts)
        _save_state(root_data, bot.id, state)
        final_sha = methods_sha
    result = _build_outcome_result(
        bot_id=bot.id,
        scope=snap.scope,
        day=snap.day,
        run_id=run_id,
        changed=new_text != old_text,
        counts=(promoted, retracted, replaced, duplicates, kept_in_log),
        rejected=rejected,
        consumed_ids=consumed_ids,
        new_methods_sha=final_sha,
    )
    audit = _RunAudit(
        digests=digests,
        applied=applied_records,
        unapplied=all_unapplied,
        files=[{"file": METHODS_FILE, "before": text_sha(old_text), "after": text_sha(new_text)}],
    )
    return result, audit


def finish_specialist_dream(
    bot: BotConfig,
    prepared: PreparedSpecialistDream,
    model_output: str | Mapping[str, object],
    *,
    data_root: Path | None = None,
    now: datetime | None = None,
    write_diary: bool = True,
    _fault_hook: Callable[[str], None] | None = None,
) -> SpecialistDreamResult:
    """Verify model proposals against `prepared.snapshot` and commit under lock on the server."""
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
    deps = _load_phase4()
    root_data = data_root if data_root is not None else app_data_root()
    when = _now(now)
    run_id = _new_run_id(bot.id, snap.day)
    pending_source_ids = [f"{ref.fact_id}@{ref.source}" for ref in snap.pending_sources]
    try:
        home = _ensure_eligible_bot(bot, root_data, deps)
    except deps.roots.BotAssetsBlocked:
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
        with deps.assets_fence(root_data, bot), bot_dir_lock(home, root_data):
            result, audit = _apply_and_commit_locked(
                bot=bot,
                home=home,
                snap=snap,
                payload=payload,
                raw_proposals=raw_proposals,
                run_id=run_id,
                root_data=root_data,
                deps=deps,
                when=when,
                fault_hook=_fault_hook,
            )
    except deps.roots.BotAssetsBlocked:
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
    if write_diary and result.status in ("completed", "skipped"):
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


def _revert_methods_ops(text: str, ops: Sequence[Mapping[str, object]]) -> str | None:
    lines = text.splitlines()
    promote_ops = [op for op in ops if op.get("action") == "promote"]
    replace_ops = [op for op in ops if op.get("action") == "replace"]
    retract_ops = [op for op in ops if op.get("action") == "retract"]

    for op in reversed(promote_ops):
        new_text = op.get("new_text")
        if not isinstance(new_text, str):
            return None
        idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i] == new_text), None)
        if idx is None:
            return None
        del lines[idx]

    moved_replaces: list[tuple[int | None, str]] = []
    for op in reversed(replace_ops):
        old_text, new_text = op.get("old_text"), op.get("new_text")
        if not isinstance(old_text, str) or not isinstance(new_text, str):
            return None
        idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i] == new_text), None)
        if idx is None:
            return None
        prev = op.get("prev_line")
        prev_int = (
            prev if isinstance(prev, int) and not isinstance(prev, bool) and prev >= 1 else None
        )
        if prev_int is None or idx == prev_int - 1:
            lines[idx] = old_text
        else:
            del lines[idx]
            moved_replaces.append((prev_int, old_text))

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

    to_insert.sort(key=lambda pair: (0, pair[0]) if pair[0] is not None else (1, 0))
    for prev_int, old_text in to_insert:
        idx = min(prev_int - 1, len(lines)) if prev_int is not None else len(lines)
        lines.insert(idx, old_text)

    return "\n".join(lines) + ("\n" if lines else "")


def undo_specialist_dream(
    *,
    data_root: Path,
    run_id: str,
    now: datetime | None = None,
) -> dict[str, str]:
    """Safely undo one specialist dream run's `methods.md` edits without un-consuming observations."""
    if _is_preview():
        raise ValueError("Preview builds never undo specialist dreaming")
    record = read_run_record(data_root, run_id)
    bot_id = record.get("bot")
    if not isinstance(bot_id, str) or not bot_id.strip():
        raise ValueError("该运行记录不是专业员工整理记录")
    if record.get("undone") is True:
        return {"status": "conflict", "summary": "该次员工整理已经撤销过了。"}
    raw_applied = record.get("applied")
    raw_files = record.get("files")
    if (
        not isinstance(raw_applied, list)
        or not raw_applied
        or not isinstance(raw_files, list)
        or not raw_files
    ):
        return {"status": "conflict", "summary": "该次员工整理没有可撤销的改动。"}
    first_file = cast(list[object], raw_files)[0]
    if not isinstance(first_file, dict):
        raise ValueError("运行记录 files 字段格式不对")
    file_entry = cast(dict[str, object], first_file)
    expected_after = file_entry.get("after")
    if file_entry.get("file") != METHODS_FILE or not isinstance(expected_after, str):
        raise ValueError("运行记录缺少 methods.md 版本摘要")

    doc = read_bots(data_root)
    bot = next((b for b in (doc.bots if doc is not None else ()) if b.id == bot_id), None)
    if bot is None:
        raise ValueError(f"未找到专业员工：{bot_id}")

    deps = _load_phase4()
    when = _now(now)
    try:
        home = _ensure_eligible_bot(bot, data_root, deps)
        with deps.assets_fence(data_root, bot), bot_dir_lock(home, data_root):
            methods_path = resolve_within_dir(home, METHODS_FILE)
            current_bytes = _read_bytes(methods_path)
            current_text = (current_bytes or b"").decode("utf-8")
            if text_sha(current_text) != expected_after:
                return {
                    "status": "conflict",
                    "summary": "methods.md 在做梦后已被修改，已停止撤销。",
                }
            ops = [
                cast(dict[str, object], item)
                for item in cast(list[object], raw_applied)
                if isinstance(item, dict)
            ]
            if len(ops) != len(cast(list[object], raw_applied)):
                raise ValueError("运行记录 applied 字段格式不对")
            restored = _revert_methods_ops(current_text, ops)
            if restored is None:
                return {
                    "status": "conflict",
                    "summary": "methods.md 的改动无法精确还原，已停止撤销。",
                }
            write_file(methods_path, restored.encode("utf-8"))
            rel_file = PurePosixPath("bots", bot.id, METHODS_FILE).as_posix()
            deps.record_bot_change(
                data_root,
                bot.id,
                by=f"dream-undo:{run_id}",
                file=rel_file,
                old=current_text,
                new=restored,
                now=when,
            )
            record["undone"] = True
            record["undone_at"] = _iso(when)
            write_run_record(data_root, record)
    except deps.roots.BotAssetsBlocked as exc:
        return {"status": "conflict", "summary": str(exc)}
    except TimeoutError:
        return {"status": "conflict", "summary": f"员工 {bot.id} 目录锁超时，未撤销。"}
    return {"status": "completed", "summary": f"已撤销员工 {bot.name or bot.id} 的本次整理。"}
