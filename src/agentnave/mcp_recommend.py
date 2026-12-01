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
from agentnave.seat_recommendation import (
    Candidate,
    Recommendation,
    RecommendationError,
    brief_with_forward_heads,
    recommend,
)
from agentnave.transport.read_api import reading_scope
from agentnave.transport.references import ForwardSpecs, parse_reference


def _candidate_payload(candidate: Candidate) -> SeatCandidatePayload:
    payload: SeatCandidatePayload = {"seat": candidate.seat, "role": candidate.role}
    if candidate.provider is not None:
        payload["provider"] = candidate.provider
    if candidate.account is not None:
        payload["account"] = candidate.account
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
        Field(description="Access the task needs; only seats with this access are candidates."),
    ],
    manager_session_id: ManagerSessionId = None,
) -> SeatRecommendationPayload:
    """Recommend one of your own seats for a task; it never dispatches. Candidates are the
    seats of list_members that can be dispatched now and have this access. Dispatch with
    start_agent(seat=...), or choose another seat; native=true means the host's built-in
    subagent (with random candidates enabled, native/model/effort only preview the first
    usable choice in order; follow the start_agent receipt). Errors start with a code:
    not_enabled, config_error, no_key, no_candidates, network, rate_limited, auth, rejected
    or bad_response; only a network failure was retried once, and nothing is
    replaced: choose a seat from list_members yourself.
    """
    found = await recommend_or_raise(task, access)
    return recommendation_payload(found)


async def recommend_or_raise(
    task: str,
    access: Literal["read", "write"],
    *,
    isolated: bool = False,
) -> Recommendation:
    """The recommendation for the running host; failures become coded tool errors."""
    try:
        return await recommend(
            task,
            access,
            runtime.HOST,
            runtime.task_excluded_providers(),
            isolated=isolated,
        )
    except RecommendationError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None


def recommendation_payload(
    found: Recommendation, started: TaskStartPayload | None = None
) -> SeatRecommendationPayload:
    candidates = [_candidate_payload(candidate) for candidate in found.candidates]
    native = found.native if started is None else started.get("reason") == "native_seat"
    if started is not None and candidates and candidates[0]["seat"] == found.seat:
        if native:
            candidates[0]["native"] = True
        else:
            candidates[0].pop("native", None)
    payload: SeatRecommendationPayload = {
        "seat": found.seat,
        "role": found.role,
        "decision_model_called": found.decision_model_called,
        "candidates": candidates,
    }
    provider = found.provider
    account = found.account
    if started is not None:
        started_provider = started.get("provider")
        if isinstance(started_provider, str):
            provider = cast(ProviderName, started_provider)
            account = started.get("account")
            if candidates and candidates[0]["seat"] == found.seat:
                candidates[0]["provider"] = provider
                if account is None:
                    candidates[0].pop("account", None)
                else:
                    candidates[0]["account"] = account
    if provider is not None:
        payload["provider"] = provider
    if account is not None:
        payload["account"] = account
    if found.difficulty is not None:
        payload["difficulty"] = found.difficulty
    if found.confidence is not None:
        payload["confidence"] = found.confidence
    if native:
        payload["native"] = True
        model = found.model if started is None else started.get("model")
        effort = found.effort if started is None else started.get("effort")
        if model:
            payload["model"] = model
        if effort:
            payload["effort"] = effort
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
        owners = conversations.db.conversation_workspaces()
        heads: list[dict[str, str]] = []
        for item in forward:
            ref = parse_reference(item if isinstance(item, str) else item.message_id)
            if owners.get(ref.conversation_id) not in scope:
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


async def choose_auto_seat(
    prompt: str,
    access: Literal["read", "write"] | None,
    provider: str | None,
    cwd: str | None,
    session_id: str | None,
    isolated: bool,
) -> Recommendation:
    """start_agent(seat="auto"): the seat the decision model picks, or a refusal before any
    task starts. Everything cheap is checked first so a refused call costs no decision. A
    native seat is returned as is; start_agent answers with a not_started receipt for it.
    isolated: the call asks for a new isolated directory."""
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
    return await recommend_or_raise(prompt, access, isolated=isolated)


def native_seat_message(found: Recommendation) -> str:
    """Why a chosen seat on the host's own CLI starts nothing, and how to run it instead."""
    return (
        f"the chosen seat {found.seat} ({found.role}) is the host's own CLI, so nothing was "
        "started. " + runtime.native_seat_guidance(runtime.HOST, found.model, found.effort)
    )
