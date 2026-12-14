"""Specialist hybrid-learning dream consolidation (ADR-0153, ADR-0152 §4–5).

Server-side planning, snapshot/prompt preparation, strict verification, locked atomic commit,
partial-write reconciliation, and non-leaking dream diary helpers for one specialist project
scope `(bot, scope)`.

Invariants:
- Never calls models, schedules runs, or adds in-process volatile state (`restart_safe`).
- Never writes in preview builds (`AGENTNAVE_PREVIEW`).
- Excludes retired `steward` and legacy non-v3 bots.
- Never mutates general memory, user rules, Skills, or raw project logs.
- Reuses Phase 4's lock order (`bot_assets_fence` -> `bot_dir_lock`) once per commit.
- Enforces ADR-0153 hybrid learning: >= 2 distinct trusted origin sources, verifiable evidence
  (no model self-claims or single-execution wins), applicability, no project-private paths or
  credentials; shared diary records scope, source ids, and outcome counts only.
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
from typing import Literal, Protocol, TypedDict, cast
from uuid import uuid4

from agentnave import bot_memory
from agentnave.bot_memory import bot_dir_lock, bot_memory_lock, sanitize_memory_text
from agentnave.bots import STEWARD_BOT_ID, BotConfig, read_bots, resolve_within_dir
from agentnave.members import data_root as app_data_root
from agentnave.memory import HISTORY_DIR
from agentnave.store import write_file

DREAMS_DIR = "dreams"
SPECIALIST_STATE_DIR = "specialist-state"
METHODS_FILE = "methods.md"
DIARY_LOCK_KEY = "dreams-diary"

PROJECT_KEY = re.compile(r"p-[0-9a-f]{24}")
_FACT_ID = re.compile(r"f-[0-9a-f]{8}")
_METHOD_ID = re.compile(r"m-[0-9a-f]{8}")
_SOURCE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,127}")
_DAY_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
_METHOD_LINE = re.compile(
    r"- \[(\d{4}-\d{2}-\d{2})\] \[(m-[0-9a-f]{8})\] \[from:([^\]\s]+)\] "
    r"\[evidence:([^\]\s]+)\] (.+)"
)
_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_ABS_PATH_HINT = re.compile(
    r"(?:^|[\s\"'`(])(?:/(?:Users|home|var|tmp|private|opt|etc|Volumes)/[^\s\"'`)>]+|"
    r"[A-Za-z]:\\[^\s\"'`)>]+|\\\\[^\s\"'`)>]+|~/[^\s\"'`)>]+|file://[^\s\"'`)>]+)"
)
_GENERAL_MEMORY_TAG = re.compile(r"\[(?:stated|observed)\]", re.IGNORECASE)
_SELF_CLAIM_TOKEN = re.compile(
    r"(?:^|[:._-])(?:self|model|llm|assumed|inferred|single|once|unverified|guess|claim)(?:$|[:._-])",
    re.IGNORECASE,
)

VERIFIABLE_EVIDENCE_PREFIXES: tuple[str, ...] = (
    "verify:",
    "test:",
    "ci:",
    "review:",
    "check:",
    "audit:",
    "user:",
    "multi-source:",
)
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
_VALID_RETRACT_REASONS = frozenset({"outdated", "conflict", "duplicate", "retracted"})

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

    def to_wire(self) -> dict[str, str]:
        return {"status": self.status, "summary": self.summary}


@dataclass(frozen=True, slots=True)
class _PromoteOp:
    text: str
    sources: tuple[tuple[str, str], ...]
    evidence: str
    applicability: str
    replaces_method_id: str | None


@dataclass(frozen=True, slots=True)
class _RetractOp:
    method_id: str
    sources: tuple[tuple[str, str], ...]
    evidence: str
    reason: str


def _status_result(
    status: DreamStatus, reason: str, *, bot_id: str, scope: str, day: str
) -> SpecialistDreamResult:
    return SpecialistDreamResult(
        status=status,
        summary=f"{status}: {reason} (scope={scope})",
        bot_id=bot_id,
        scope=scope,
        day=day,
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


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except FileNotFoundError:
        return None


def _sha256(data: bytes | None) -> str:
    return hashlib.sha256(data or b"").hexdigest()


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


def _render_prompt(
    bot: BotConfig,
    scope: str,
    day: str,
    methods_sha: str,
    logs_sha: str,
    methods: Sequence[_Method],
    pending_obs: Sequence[_Observation],
    historical_obs: Sequence[_Observation],
) -> str:
    fmt_m = (
        "\n".join(
            f"- [{m['method_id']}] [{m['date']}] [from:{','.join(m['sources'])}] "
            f"[evidence:{m['evidence']}] {m['text']}"
            for m in methods
        )
        or "(none)"
    )
    fmt_p = (
        "\n".join(
            f"- [{o['fact_id']}] [{o['date']}] [src:{o['source']}] {o['text']}" for o in pending_obs
        )
        or "(none)"
    )
    fmt_h = (
        "\n".join(
            f"- [{o['fact_id']}] [{o['date']}] [src:{o['source']}] {o['text']}"
            for o in historical_obs
        )
        or "(none)"
    )
    return (
        "你是专业员工经验整理器（仅输出 JSON 建议，严禁直接修改任何文件、通用记忆、用户规则或 Skill）。\n"
        f"目标员工: {bot.id}\n目标范围: {scope}\n本地日期: {day}\n"
        f"expected_methods_sha: {methods_sha}\nexpected_logs_sha: {logs_sha}\n\n"
        "严格遵循 ADR-0153 混合学习规则：\n"
        "1. 仅基于本范围材料判断，不得引用未提供来源或跨项目猜想；没有可迁移方法时全部保留在项目日志"
        "（`keep_in_log` 或 `proposals: []`）是正常结果，切勿为了凑数机械提炼。\n"
        "2. 项目日志保留与可迁移方法严格分开：项目专有事实、仅一次成功、无法核实或含私料的观察输出"
        " `keep_in_log`，留在原项目日志；只有真正跨项目可复用的方法才输出 `promote` 写入 `methods.md`。\n"
        f'3. 观察引用规范：每个动作的 `sources` 统一写成当前范围的引用数组 `["{scope}/<fact_id>"]`'
        "（`<fact_id>` 取观察行首的 `f-xxxxxxxx`）；不要把 `[src:...]` 放进 `sources`，"
        "也不要另建 `observation_ids`、`title`、`method` 等未定义字段。"
        "观察行中的 `[src:...]` 仅用于判断来源是否可信且彼此独立"
        "（以 `self:`/`model:`/`llm:`/`dream:`/`brief:`/`prompt:`/`relay:`/`unverified:` 开头的来源不可信）。\n"
        "4. `evidence` 规范：必须是单个无空格的 ASCII 标识（仅含字母、数字、`:._-`，最长 128 字符），"
        "以 `verify:`、`test:`、`ci:`、`review:`、`check:`、`audit:`、`user:` 或 `multi-source:` 开头且冒号后非空；"
        "禁止使用自称或未核实词（`self`/`model`/`llm`/`assumed`/`inferred`/`single`/`once`/`unverified`/`guess`/`claim`）。\n"
        "5. `promote` 判据：须同时满足：(a) `sources` 含 >=2 条本范围观察且对应 >=2 个不同可信 `[src:...]`，"
        "其中至少 1 条来自「本次新增待处理观察」；(b) `evidence` 符合上述规范；"
        "(c) `text` 与 `applicability` 均为非空单行，严禁包含绝对路径、项目目录/仓库标识、`p-...`、`f-...`、"
        "凭据/私料或 `[stated]`/`[observed]` 标签。"
        "仅当替换「现有已验证方法」中的某条方法时，才额外填 `replaces_method_id`（`m-xxxxxxxx`）；新增方法时省略。\n"
        "6. `retract` 判据：仅在「现有已验证方法」过时、冲突或重复时使用；`method_id` 须存在于现有方法中，"
        "`sources` 至少含 1 条来自「本次新增待处理观察」的可信观察，`evidence` 符合上述规范，"
        "`reason` 只能取 `outdated`、`conflict`、`duplicate`、`retracted` 之一；"
        "同一 `method_id` 在本批内不可同时替换与撤销。\n\n"
        "只输出一个 JSON 对象（不要输出额外说明，字段名须严格匹配）：\n"
        f'{{"bot":"{bot.id}","scope":"{scope}","expected_methods_sha":"{methods_sha}",'
        f'"expected_logs_sha":"{logs_sha}","proposals":[...]}}\n\n'
        "每种操作的最小可用结构（仅用这一种格式）：\n"
        f'- keep_in_log: {{"action":"keep_in_log","sources":["{scope}/<fact_id>"],"reason":"<简短原因>"}}\n'
        f'- promote: {{"action":"promote","text":"<单行可迁移方法>","applicability":"<单行适用条件>",'
        f'"evidence":"verify:<ascii-id>","sources":["{scope}/<fact_id_1>","{scope}/<fact_id_2>"]}}'
        '（替换旧方法时再加 `"replaces_method_id":"m-xxxxxxxx"`）\n'
        f'- retract: {{"action":"retract","method_id":"m-xxxxxxxx","reason":"outdated",'
        f'"evidence":"review:<ascii-id>","sources":["{scope}/<fact_id>"]}}\n\n'
        f"## 现有已验证方法 (methods.md)\n{fmt_m}\n\n"
        f"## 本次新增待处理观察 ({scope})\n{fmt_p}\n\n"
        f"## 同项目既有观察（仅用于交叉核实与去重）\n{fmt_h}\n"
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
    _ensure_eligible_bot(bot, root_data, deps)
    if scope not in {item["key"] for item in deps.projects.list_projects(bot)}:
        raise ValueError(f"Unknown project scope {scope!r} for specialist {bot.id!r}")

    methods_sha, methods = deps.projects.read_methods(bot)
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
        methods,
        [obs for obs in observations if obs["fact_id"] in pending_ids],
        [obs for obs in observations if obs["fact_id"] not in pending_ids],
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
        known_method_ids=tuple(item["method_id"] for item in methods),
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
    return True, SpecialistDreamResult(
        status="completed",
        summary=f"completed: recovered_partial_commit (scope={scope})",
        bot_id=bot.id,
        scope=scope,
        day=day,
        consumed_sources=consumed_ids,
        recovered=True,
        new_methods_sha=current_sha,
    )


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


def _valid_evidence(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip()
    folded = token.casefold()
    if not _SOURCE_TOKEN.fullmatch(token):
        return None
    if not any(folded.startswith(p) and len(folded) > len(p) for p in VERIFIABLE_EVIDENCE_PREFIXES):
        return None
    return None if _SELF_CLAIM_TOKEN.search(folded) else token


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
    snapshot_method_ids: set[str]
    existing_method_ids: set[str]
    touched_methods: set[str]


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
    if len(sources) < 2 or len({origin for _, _, origin in sources}) < 2:
        return "insufficient_distinct_sources"
    evidence = _valid_evidence(item.get("evidence"))
    if evidence is None:
        return "unverifiable_evidence"
    applicability = item.get("applicability")
    if not isinstance(applicability, str) or not _one_line(applicability):
        return "missing_applicability"
    cleaned_app, app_blocked = sanitize_memory_text(applicability)
    if app_blocked:
        return "secret_detected"
    app_line = _one_line(cleaned_app)
    if not app_line:
        return "missing_applicability"
    if _contains_project_leak(app_line, ctx.projects):
        return "project_leak_detected"
    raw_text = item.get("text")
    if not isinstance(raw_text, str):
        return "empty_method_text"
    cleaned, blocked = sanitize_memory_text(raw_text)
    if blocked:
        return "secret_detected"
    line = _one_line(cleaned)
    if not line:
        return "empty_method_text"
    if _contains_project_leak(line, ctx.projects):
        return "project_leak_detected"
    replaces_raw = item.get("replaces_method_id")
    replaces_id: str | None = None
    if replaces_raw not in (None, ""):
        if not isinstance(replaces_raw, str) or not _METHOD_ID.fullmatch(replaces_raw):
            return "invalid_replaces_method_id"
        if (
            replaces_raw not in ctx.snapshot_method_ids
            or replaces_raw not in ctx.existing_method_ids
        ):
            return "unknown_replaces_method_id"
        if replaces_raw in ctx.touched_methods:
            return "conflicting_method_edit"
        ctx.touched_methods.add(replaces_raw)
        replaces_id = replaces_raw
    out.append(
        _PromoteOp(line, tuple((s, f) for s, f, _ in sources), evidence, app_line, replaces_id)
    )
    return None


def _validate_retract(
    item: dict[str, object], ctx: _ValidationCtx, out: list[_RetractOp]
) -> str | None:
    method_id = item.get("method_id")
    if not isinstance(method_id, str) or not _METHOD_ID.fullmatch(method_id):
        return "invalid_method_id"
    if method_id not in ctx.snapshot_method_ids or method_id not in ctx.existing_method_ids:
        return "unknown_method_id"
    if method_id in ctx.touched_methods:
        return "conflicting_method_edit"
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
    evidence = _valid_evidence(item.get("evidence"))
    if evidence is None:
        return "unverifiable_evidence"
    reason = str(item.get("reason", "")).strip().casefold()
    if reason not in _VALID_RETRACT_REASONS:
        return "invalid_retract_reason"
    ctx.touched_methods.add(method_id)
    out.append(_RetractOp(method_id, tuple((s, f) for s, f, _ in sources), evidence, reason))
    return None


def _validate_proposals(
    proposals: Sequence[object],
    *,
    snapshot: SpecialistDreamSnapshot,
    disk_obs: Sequence[_Observation],
    projects: Sequence[_ProjectInfo],
    existing_method_ids: set[str],
) -> tuple[list[_PromoteOp], list[_RetractOp], int, list[str]]:
    ctx = _ValidationCtx(
        snapshot=snapshot,
        known_by_key={(ref.scope, ref.fact_id): ref for ref in snapshot.known_sources},
        pending_keys={(ref.scope, ref.fact_id) for ref in snapshot.pending_sources},
        disk_by_key={(snapshot.scope, obs["fact_id"]): obs for obs in disk_obs},
        projects=projects,
        snapshot_method_ids=set(snapshot.known_method_ids),
        existing_method_ids=existing_method_ids,
        touched_methods=set(),
    )
    promotes: list[_PromoteOp] = []
    retracts: list[_RetractOp] = []
    kept_in_log = 0
    rejected: list[str] = []
    for raw in proposals:
        if not isinstance(raw, dict):
            rejected.append("invalid_proposal_shape")
            continue
        item = cast(dict[str, object], raw)
        action = str(item.get("action", "")).strip()
        if action == "keep_in_log":
            kept_in_log += 1
        elif action == "promote":
            if err := _validate_promote(item, ctx, promotes):
                rejected.append(err)
        elif action == "retract":
            if err := _validate_retract(item, ctx, retracts):
                rejected.append(err)
        else:
            rejected.append("unsupported_action")
    return promotes, retracts, kept_in_log, rejected


def _format_method_text(text: str, applicability: str) -> str:
    if applicability.casefold() in text.casefold():
        return text
    return f"{text}（适用：{applicability}）"


def _apply_method_ops(
    old_text: str, promotes: Sequence[_PromoteOp], retracts: Sequence[_RetractOp], when: datetime
) -> tuple[str, int, int, int, int]:
    retract_ids = {op.method_id for op in retracts}
    surviving_rows: list[tuple[str | None, str]] = []
    retracted_count = 0
    for row in old_text.splitlines(keepends=True):
        match = _METHOD_LINE.fullmatch(row.rstrip("\r\n"))
        if match and match[2] in retract_ids:
            retracted_count += 1
            continue
        surviving_rows.append((match[2] if match else None, row))

    existing_by_id: dict[str, str] = {}
    for mid, row in surviving_rows:
        if mid is not None and (m := _METHOD_LINE.fullmatch(row.rstrip("\r\n"))):
            existing_by_id[mid] = _one_line(m[5]).casefold()

    replaced_ids: set[str] = set()
    added_lines: list[str] = []
    added_norms: set[str] = set()
    promoted_count = replaced_count = duplicates_count = 0
    for op in promotes:
        full_text = _format_method_text(op.text, op.applicability)
        norm = full_text.casefold()
        other_existing = {
            val for mid, val in existing_by_id.items() if mid != op.replaces_method_id
        }
        if norm in other_existing or norm in added_norms:
            duplicates_count += 1
            continue
        added_norms.add(norm)
        if op.replaces_method_id is not None and op.replaces_method_id in existing_by_id:
            replaced_ids.add(op.replaces_method_id)
            del existing_by_id[op.replaces_method_id]
            replaced_count += 1
        else:
            promoted_count += 1
        refs = ",".join(f"{s}/{f}" for s, f in op.sources)
        added_lines.append(
            f"- [{when.date().isoformat()}] [m-{uuid4().hex[:8]}] "
            f"[from:{refs}] [evidence:{op.evidence}] {full_text}\n"
        )

    kept_rows = [row for mid, row in surviving_rows if mid not in replaced_ids]
    new_text = "".join(kept_rows)
    for line in added_lines:
        new_text += ("\n" if new_text and not new_text.endswith("\n") else "") + line
    return new_text, promoted_count, retracted_count, replaced_count, duplicates_count


def _commit_methods_with_checkpoint(
    *,
    bot: BotConfig,
    scope: str,
    day: str,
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
            f"skipped: no_verified_changes duplicates={duplicates} "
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
    )


def _apply_and_commit_locked(
    *,
    bot: BotConfig,
    home: Path,
    snap: SpecialistDreamSnapshot,
    raw_proposals: Sequence[object],
    root_data: Path,
    deps: _Phase4Deps,
    when: datetime,
    fault_hook: Callable[[str], None] | None,
) -> SpecialistDreamResult:
    had_pending, recovered = _reconcile_locked(bot, snap.scope, home, root_data, deps, when)
    if recovered is not None:
        return recovered
    methods_bytes = _read_bytes(resolve_within_dir(home, METHODS_FILE))
    methods_sha = _sha256(methods_bytes)
    _, existing_methods = deps.projects.read_methods(bot)
    disk_obs = deps.projects.read_project_observations(bot, snap.scope)
    state_sha, state = _load_state(root_data, bot.id)
    if methods_sha != snap.methods_sha or _logs_fingerprint(disk_obs) != snap.project_logs_sha:
        return _status_result(
            "conflict", "concurrent_modification", bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    if not had_pending and state_sha != snap.state_sha:
        return _status_result(
            "conflict", "concurrent_state_change", bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    consumed = _consumed_map(state, snap.scope)
    still_pending = [
        ref for ref in snap.pending_sources if consumed.get(ref.fact_id, {}).get("sha") != ref.sha
    ]
    if not still_pending:
        return SpecialistDreamResult(
            status="skipped",
            summary=f"skipped: no_pending_sources (scope={snap.scope})",
            bot_id=bot.id,
            scope=snap.scope,
            day=snap.day,
            new_methods_sha=methods_sha,
        )
    promotes, retracts, kept_in_log, rejected = _validate_proposals(
        raw_proposals,
        snapshot=snap,
        disk_obs=disk_obs,
        projects=deps.projects.list_projects(bot),
        existing_method_ids={item["method_id"] for item in existing_methods},
    )
    old_text = (methods_bytes or b"").decode("utf-8")
    new_text, promoted, retracted, replaced, duplicates = _apply_method_ops(
        old_text, promotes, retracts, when
    )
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
    return _build_outcome_result(
        bot_id=bot.id,
        scope=snap.scope,
        day=snap.day,
        changed=new_text != old_text,
        counts=(promoted, retracted, replaced, duplicates, kept_in_log),
        rejected=rejected,
        consumed_ids=consumed_ids,
        new_methods_sha=final_sha,
    )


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
        return _status_result(
            "failed", "invalid_model_json", bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    raw_proposals = _validate_envelope(payload, snap)
    if isinstance(raw_proposals, str):
        return _status_result(
            "failed", raw_proposals, bot_id=bot.id, scope=snap.scope, day=snap.day
        )
    try:
        with deps.assets_fence(root_data, bot), bot_dir_lock(home, root_data):
            result = _apply_and_commit_locked(
                bot=bot,
                home=home,
                snap=snap,
                raw_proposals=raw_proposals,
                root_data=root_data,
                deps=deps,
                when=_now(now),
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
