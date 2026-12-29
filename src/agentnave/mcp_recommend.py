"""MCP tool that asks the decision model which of the user's own seats suits a task."""

from __future__ import annotations

from typing import Annotated, Literal, cast

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from agentnave import mcp_runtime as runtime
from agentnave.mcp_payloads import (
    SeatCandidatePayload,
    SeatRecommendationPayload,
    TaskStartPayload,
)
from agentnave.mcp_runtime import ManagerSessionId, Runtime, _conversations
from agentnave.orchestration_roles import ProviderName
from agentnave.review_depth import REVIEW_WAIVED_NEXT, ReviewBrief, decide_depth
from agentnave.seat_recommendation import (
    Candidate,
    Recommendation,
    RecommendationError,
    brief_with_forward_heads,
    check_review_depth,
    recommend,
)
from agentnave.transport.read_api import reading_scope
from agentnave.transport.references import ForwardSpecs, parse_reference

_REVIEW_NEXT = (
    "Start one new read-only task per slot with start_agent (seat, role, prompt, implementers), "
    "and put `record` in the review record."
)


def _candidate_payload(candidate: Candidate) -> SeatCandidatePayload:
    payload: SeatCandidatePayload = {"role": candidate.role}
    if candidate.bot is None:
        payload["seat"] = candidate.seat
    if candidate.bot is not None:
        payload["bot"] = candidate.bot
    if candidate.bot_name is not None:
        payload["bot_name"] = candidate.bot_name
    if candidate.provider is not None:
        payload["provider"] = candidate.provider
    if candidate.account is not None:
        payload["account"] = candidate.account
    if candidate.account_kind is not None:
        payload["account_kind"] = candidate.account_kind
    if candidate.difficulty is not None:
        payload["difficulty"] = candidate.difficulty
    if candidate.probability is not None:
        payload["probability"] = candidate.probability
    if candidate.native:
        payload["native"] = True
    return payload


async def recommend_seat(
    task: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "The task text to judge by; pass the prompt you mean to dispatch. It is sent to "
                "an external decision model, only its beginning and end when long: leave out "
                "secrets."
            ),
        ),
    ],
    access: Annotated[
        Literal["read", "write"],
        Field(description="Execution access for this task. Image generation requires write."),
    ],
    manager_session_id: ManagerSessionId = None,
    review: Annotated[
        ReviewBrief | None,
        Field(
            description=(
                "Judge only how deep a review this change needs (review_settings.auto_depth on); "
                "task is its title, access is read. Not when the user asked for a review or named its depth."
            )
        ),
    ] = None,
    swarm_role: Literal["worker", "sub_boss"] | None = None,
) -> SeatRecommendationPayload:
    """Recommend an available task seat or specialist for the task without starting
    anything. Returns the selected seat/specialist and alternatives. With `review`, returns only
    the review depth and the review slots to dispatch.
    """
    if review is not None:
        if swarm_role == "sub_boss":
            raise ToolError("Review slots cannot act as sub_boss.")
        return await _review_depth(task, access, review)
    found = await recommend_or_raise(task, access, sub_boss=swarm_role == "sub_boss")
    return recommendation_payload(found)


async def _review_depth(
    title: str, access: Literal["read", "write"], brief: ReviewBrief
) -> SeatRecommendationPayload:
    if access != "read":
        raise ToolError("review needs access='read'.")
    try:
        check_review_depth(runtime.HOST)
    except RecommendationError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None
    found = await decide_depth(title, brief)
    return {
        "role": "review",
        "decision_model_called": found["decision_model_called"],
        "candidates": [],
        "review": found,
        "next": REVIEW_WAIVED_NEXT if found["depth"] == "waived" else _REVIEW_NEXT,
    }


async def recommend_or_raise(
    task: str,
    access: Literal["read", "write"],
    *,
    isolated: bool = False,
    sub_boss: bool = False,
) -> Recommendation:
    """The recommendation for the running host; failures become coded tool errors."""
    try:
        return await recommend(
            task,
            access,
            runtime.HOST,
            runtime.task_excluded_providers(),
            isolated=isolated,
            sub_boss=sub_boss,
        )
    except RecommendationError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None


def recommendation_payload(
    found: Recommendation, started: TaskStartPayload | None = None
) -> SeatRecommendationPayload:
    # Successful running start_agent receipts keep only the chosen hit summary and omit
    # losing candidates / fields already echoed at top level (ADR-0117 2026-12-26 revision).
    # Standalone recommend_seat and not_started/native_seat receipts keep full candidates.
    if started is not None and started.get("status") == "running":
        compact: SeatRecommendationPayload = {
            "role": found.role,
            "decision_model_called": found.decision_model_called,
        }
        if found.bot is None:
            compact["seat"] = found.seat
        else:
            compact["bot"] = found.bot
        if found.bot_name is not None:
            compact["bot_name"] = found.bot_name
        if found.difficulty is not None:
            compact["difficulty"] = found.difficulty
        if found.confidence is not None:
            compact["confidence"] = round(found.confidence, 2)
        if found.note:
            compact["note"] = found.note
        return compact

    candidates = [_candidate_payload(candidate) for candidate in found.candidates]
    native = (
        False
        if found.bot is not None
        else (found.native if started is None else started.get("reason") == "native_seat")
    )
    # The choice comes first, so its receipt follows what really started.
    chosen_first = bool(candidates) and found.candidates[0].seat == found.seat
    if started is not None and chosen_first:
        if native:
            candidates[0]["native"] = True
        else:
            candidates[0].pop("native", None)
    payload: SeatRecommendationPayload = {
        "role": found.role,
        "decision_model_called": found.decision_model_called,
        "candidates": candidates,
    }
    if found.bot is None:
        payload["seat"] = found.seat
    else:
        payload["bot"] = found.bot
    if found.bot_name is not None:
        payload["bot_name"] = found.bot_name
    provider = found.provider
    account = found.account
    account_kind = found.account_kind
    if started is not None:
        started_provider = started.get("provider")
        if isinstance(started_provider, str):
            provider = cast(ProviderName, started_provider)
            account = started.get("account")
            account_kind = started.get("account_kind")
            if chosen_first:
                candidates[0]["provider"] = provider
                if account is None:
                    candidates[0].pop("account", None)
                else:
                    candidates[0]["account"] = account
                if account_kind is None:
                    candidates[0].pop("account_kind", None)
                else:
                    candidates[0]["account_kind"] = account_kind
    if provider is not None:
        payload["provider"] = provider
    if account is not None:
        payload["account"] = account
    if account_kind is not None:
        payload["account_kind"] = account_kind
    if found.difficulty is not None:
        payload["difficulty"] = found.difficulty
    if found.confidence is not None:
        payload["confidence"] = found.confidence
    if native or found.bot is not None:
        if native:
            payload["native"] = True
        model = found.model if started is None else started.get("model")
        effort = found.effort if started is None else started.get("effort")
        if model:
            payload["model"] = model
        if effort:
            payload["effort"] = effort
        if (fast := found.fast if started is None else started.get("fast")) is not None:
            payload["fast"] = fast
    if found.note:
        payload["note"] = found.note
    return payload


def forwarded_decision_brief(
    ctx: Context[Runtime],
    task: str,
    forward: ForwardSpecs | None,
    session: str | None,
) -> str:
    if not forward:
        return task
    try:
        conversations = _conversations(ctx)
        if len(forward) > 20:
            raise ValueError("forward accepts at most 20 message ids")
        scope = reading_scope(conversations, session)
        if not scope:
            raise ValueError("forwarding needs a known manager session")
        heads: list[dict[str, str]] = []
        seen: dict[str, str | None] = {}
        for item in forward:
            ref = parse_reference(item if isinstance(item, str) else item.message_id)
            if ref.conversation_id not in seen:
                _, seen[ref.conversation_id] = conversations.db.conversation_workspace(
                    ref.conversation_id
                )
            if seen[ref.conversation_id] not in scope:
                raise ValueError(f"forward id {ref.message_id} is not in this manager workspace")
            found = conversations.db.forward_head(ref.conversation_id, ref.message_id)
            if found is None:
                raise ValueError(
                    f"forward id {ref.message_id} is not a succeeded task or committed message"
                )
            sha, head = found
            if ref.sha and not sha.startswith(ref.sha):
                raise ValueError(
                    f"Version mismatch for {ref.message_id}: current fingerprint is {sha[:8]}"
                )
            heads.append(head)
        return brief_with_forward_heads(task, heads)
    except (ValueError, OSError) as exc:
        raise ToolError(str(exc)) from exc


def check_auto_seat(
    access: Literal["read", "write"] | None,
    provider: str | None,
    cwd: str | None,
    session_id: str | None,
) -> Literal["read", "write"]:
    """Refuse a seat="auto" task whose fields leave nothing to choose; returns its access."""
    if session_id is not None:
        raise ToolError(
            "seat='auto' cannot be combined with session_id: a resumed thread keeps its seat. "
            "Omit seat, or name the seat to start a new thread."
        )
    if provider is not None:
        raise ToolError(
            "seat='auto' cannot be combined with provider: the chosen seat decides the CLI. "
            "Omit provider, or name the seat."
        )
    if access is None:
        raise ToolError("seat='auto' needs access (read or write).")
    if cwd is None:
        raise ToolError("cwd is required for a new task; pass an absolute existing directory")
    return access


async def choose_auto_seat(
    prompt: str,
    access: Literal["read", "write"],
    isolated: bool,
    *,
    sub_boss: bool = False,
) -> Recommendation:
    """The seat or specialist the decision model picks for a seat="auto" task whose fields
    start_agent has already checked, so a refused call costs no decision. A native seat is returned
    as is; start_agent answers with a not_started receipt for it.
    isolated: the call asks for a new isolated directory."""
    return await recommend_or_raise(
        prompt,
        access,
        isolated=isolated,
        sub_boss=sub_boss,
    )
