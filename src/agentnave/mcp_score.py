"""MCP tool `score`: batch scoring of text and local image, audio, video and PDF files over the
decision engine (ADR-0149)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Annotated

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AfterValidator, Field

from agentnave import decision_engine
from agentnave.decision_engine import DecisionModelConfig
from agentnave.decision_model import DecisionError
from agentnave.decision_sources import (
    CAPABILITIES,
    DECISION_DEFAULT_MODELS,
    DecisionProvider,
    Modality,
    sources_supporting,
)
from agentnave.mcp_payloads import ScoreTaskPayload
from agentnave.mcp_runtime import (
    ManagerSessionId,
    Runtime,
    _conversations,
    _scores,
    _short_title,
)
from agentnave.members import data_root
from agentnave.score_paths import ScorePathError, check_local_file, read_items_file
from agentnave.score_rules import (
    MAX_SCORE_ITEMS,
    MAX_TOP_N,
    ScoreCheckInput,
    ScoreItemInput,
    ScoreRuleInput,
    checks_document,
    normalize_items,
    parse_items_jsonl,
    validate_checks_and_rules,
)
from agentnave.score_tasks import PreparedScoreItem
from agentnave.seats import DecisionModelFileError, read_decision_model

# Text-only batches up to this size wait inline for up to INLINE_WAIT_SECONDS before returning a
# running handle for wait/cancel.
INLINE_MAX_TEXT_ITEMS = 5
INLINE_WAIT_SECONDS = 15.0


def resolve_score_source(source: DecisionProvider | None) -> DecisionModelConfig:
    """Resolve the decision source for one score task.

    Precedence: explicit ``source`` > configured decision model. Independent of the seat picker
    and never switches sources automatically (ADR-0149 §2).
    """
    try:
        document = read_decision_model()
    except DecisionModelFileError as exc:
        raise ToolError(f"config_error: {exc}") from None

    effective = source
    if effective is None:
        try:
            return decision_engine.decision_config(document)
        except DecisionError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from None

    if document is not None and document.decision_provider == effective:
        return DecisionModelConfig(
            provider=effective,
            model=document.decision_model,
            base_url=document.decision_base_url,
        )
    if effective == "custom":
        base_url = document.decision_base_url if document is not None else None
        model = document.decision_model if document is not None else ""
        if not base_url or not model:
            raise ToolError(
                "config_error: source='custom' needs a custom decision endpoint and model "
                "configured in Settings → Orchestration & seats → Decision model."
            )
        return DecisionModelConfig(provider="custom", model=model, base_url=base_url)
    return DecisionModelConfig(provider=effective, model=DECISION_DEFAULT_MODELS[effective])


def _check_modalities(
    items: Sequence[tuple[str, ScoreItemInput]], config: DecisionModelConfig
) -> None:
    caps = CAPABILITIES[config.provider]
    required: list[Modality] = []
    for _, item in items:
        assert item.kind != "url"  # rejected while validating the item
        modality: Modality = item.kind
        if modality not in required:
            required.append(modality)
    for modality in required:
        if modality not in caps.modalities:
            supported = ", ".join(sources_supporting(modality))
            raise ToolError(
                f"Source {config.provider!r} does not support {modality!r} items. "
                f"Sources supporting {modality!r}: {supported}. Pass source=... or change the "
                "configured decision source; AgentNave never switches sources automatically."
            )


def _prepare_items(
    normalized: Sequence[tuple[str, ScoreItemInput]],
    config: DecisionModelConfig,
    cwd: str | None,
) -> list[PreparedScoreItem]:
    caps = CAPABILITIES[config.provider]
    root = data_root()
    prepared: list[PreparedScoreItem] = []
    for index, (item_id, item) in enumerate(normalized):
        kind = item.kind
        if kind == "text":
            assert item.text is not None
            prepared.append(PreparedScoreItem(index=index, id=item_id, kind="text", text=item.text))
            continue
        assert kind != "url" and item.path is not None
        if kind == "image":
            assert caps.max_image_bytes is not None
            max_bytes, allowed_mimes = caps.max_image_bytes, caps.image_mime_types
        else:
            limit = caps.media[kind]
            max_bytes, allowed_mimes = limit.max_bytes, limit.mime_types
        try:
            checked = check_local_file(
                item.path,
                cwd,
                kind=kind,
                data_dir=root,
                max_bytes=max_bytes,
                allowed_mimes=allowed_mimes,
                source_name=config.provider,
            )
        except ScorePathError as exc:
            raise ToolError(str(exc)) from None
        prepared.append(PreparedScoreItem(index=index, id=item_id, kind=kind, file=checked))
    return prepared


def _load_items_manifest(items_path: str, cwd: str | None) -> list[ScoreItemInput]:
    """Read and strictly parse an items_path JSONL manifest on a worker thread."""
    raw_items = read_items_file(items_path, cwd, data_dir=data_root())
    return parse_items_jsonl(raw_items, caller_path=items_path)


async def _execute_score(
    title: str,
    items: list[ScoreItemInput] | None,
    items_path: str | None,
    checks: dict[str, ScoreCheckInput],
    rules: dict[str, ScoreRuleInput] | None,
    top_n: int | None,
    rank_by: str | None,
    source: DecisionProvider | None,
    cwd: str | None,
    manager_session_id: str | None,
    ctx: Context[Runtime],
) -> ScoreTaskPayload:
    from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

    try:
        ensure_new_work_allowed(_conversations(ctx).root, action="starting batch scoring")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc

    if items is not None and items_path is not None:
        raise ToolError("Pass either items or items_path, not both. Correct the request and retry.")
    if items is None and items_path is None:
        raise ToolError("Pass either items or items_path. Correct the request and retry.")

    if items_path is not None:
        try:
            resolved_items = await asyncio.to_thread(_load_items_manifest, items_path, cwd)
        except ScorePathError as exc:
            raise ToolError(str(exc)) from None
        except ValueError as exc:
            raise ToolError(f"{exc}. Correct the request and retry.") from None
    else:
        assert items is not None
        resolved_items = items

    try:
        normalized = normalize_items(resolved_items)
        questions, validated_rules, resolved_rank_by = validate_checks_and_rules(
            checks, rules, top_n=top_n, rank_by=rank_by
        )
    except ValueError as exc:
        raise ToolError(f"{exc}. Correct the request and retry.") from None

    config = resolve_score_source(source)
    _check_modalities(normalized, config)
    prepared = await asyncio.to_thread(_prepare_items, normalized, config, cwd)

    try:
        client = decision_engine.client_for_config(config)
        uploader = (
            decision_engine.files_for_config(config)
            if any(item.kind in ("audio", "video", "pdf") for item in prepared)
            else None
        )
    except DecisionError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None

    try:
        inbox_key = _conversations(ctx).inbox_key(manager_session_id)
    except ValueError:
        inbox_key = None

    scores = _scores(ctx)
    job = scores.start_job(
        config=config,
        client=client,
        items=prepared,
        questions=questions,
        rules=validated_rules,
        top_n=top_n,
        rank_by=resolved_rank_by,
        title=title,
        inbox_key=inbox_key,
        uploader=uploader,
        checks_doc=checks_document(checks, validated_rules),
    )
    score_id = job.score_id

    inline_eligible = len(prepared) <= INLINE_MAX_TEXT_ITEMS and all(
        item.kind == "text" for item in prepared
    )
    if inline_eligible:
        finished = await scores.wait(score_id, INLINE_WAIT_SECONDS)
        if finished:
            scores.mark_delivered(score_id)
            return scores.payload(score_id, reason="finished")

    ctx.request_context.lifespan_context.refresh_inbox()
    payload = scores.payload(score_id, reason="started")
    payload["next"] = (
        f"Scoring is running in the background. Collect stats, top_n, and results_path with "
        f"wait(ids=[{score_id!r}]) (pass wait_seconds=0 to check progress), or stop early "
        f"with cancel(id={score_id!r})."
    )
    return payload


def _score_title(title: str) -> str:
    cleaned = title.strip()
    if not cleaned:
        raise ValueError("title must not be blank")
    checked = _short_title(cleaned)
    assert checked is not None
    return checked


async def score(
    title: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Short human-readable task title in the user's language saying what is being "
                "evaluated (max 48 columns, about 24 CJK characters)."
            ),
        ),
        AfterValidator(_score_title),
    ],
    checks: Annotated[
        dict[str, ScoreCheckInput],
        Field(
            description=(
                "Named checks ([A-Za-z0-9_-]{1,64}): yes_no (instructions), choice (instructions "
                "+ options map), or score (instructions + ordered levels, lowest first). One "
                "positive question per check; the model never sees the key, so instructions must "
                "say everything. Add a short label in the user's language for display. Score "
                "levels describe concrete situations, never bare numbers. For a catch-all choice "
                "use 'other', not positional names (Gemini reorders options alphabetically)."
            ),
        ),
    ],
    items: Annotated[
        list[ScoreItemInput] | None,
        Field(
            min_length=1,
            max_length=MAX_SCORE_ITEMS,
            description=(
                "Inline objects (mutually exclusive with items_path): {kind:'text', text:...} or "
                "{kind:'image'|'audio'|'video'|'pdf', path:...} (optional id). Format is read from "
                "the file header and must match kind; AgentNave's own data and system credential "
                "directories are refused. audio/video/pdf need source gemini (Files API; up to "
                "2 GiB, PDF 50 MiB). URLs are not supported."
            ),
        ),
    ] = None,
    items_path: Annotated[
        str | None,
        Field(
            min_length=1,
            description=(
                "Local UTF-8 JSONL manifest path (up to 16 MiB, mutually exclusive with items), "
                "one ScoreItemInput JSON object per non-empty line; prefer this for large text "
                "batches. Relative paths resolve against cwd."
            ),
        ),
    ] = None,
    rules: Annotated[
        dict[str, ScoreRuleInput] | None,
        Field(
            description=(
                "Optional per-check rules: yes_no min_probability; choice allowed (+ optional "
                "min_probability); score min_score; optional min_confidence. All pass -> keep; "
                "any fail -> drop; refused/missing/low-confidence/request error -> review. "
                "min_confidence means different things per source (Gemini: top option share, "
                "often 0.4-0.5 for multi-level score), so avoid high thresholds; Gemini Decision 2 "
                "yes_no probabilities span the full 0-1 range (Decision 1: 0.01-0.99)."
            ),
        ),
    ] = None,
    top_n: Annotated[
        int | None,
        Field(
            ge=1, le=MAX_TOP_N, description="Top N kept items ranked descending by a score check."
        ),
    ] = None,
    rank_by: Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=64,
            description="Score check name for top_n (auto-selected when only one score check exists).",
        ),
    ] = None,
    source: Annotated[
        DecisionProvider | None,
        Field(
            description=(
                "Optional decision source override (default: the configured decision model); "
                "unsupported modalities or missing keys fail without switching sources."
            ),
        ),
    ] = None,
    cwd: Annotated[
        str | None,
        Field(
            min_length=1,
            description=(
                "Absolute directory that relative file paths resolve against; not needed for "
                "text or absolute paths."
            ),
        ),
    ] = None,
    manager_session_id: ManagerSessionId = None,
    *,
    ctx: Context[Runtime],
) -> ScoreTaskPayload:
    """Evaluate a batch of text or local image, audio, video or PDF items with the decision
    engine and classify each as keep, drop, or review.

    Pass either inline items or a local JSONL manifest via items_path. Small text-only batches
    (up to 5 items) wait briefly inline and return the finished summary; larger or file batches
    return a score_id immediately. Collect finished stats, top_n, and the JSONL results_path
    with wait(ids=[score_id]), or stop early with cancel(id=score_id). Follow the
    agn-score Skill.
    """
    return await _execute_score(
        title,
        items,
        items_path,
        checks,
        rules,
        top_n,
        rank_by,
        source,
        cwd,
        manager_session_id,
        ctx,
    )
