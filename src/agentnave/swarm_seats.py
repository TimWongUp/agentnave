"""Resolve ordinary seats for the controlled swarm channel, without caller-supplied CLI options."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from agentnave import accounts, provider_health
from agentnave.collab.sidecar import SidecarError, SwarmSpec
from agentnave.members import ProviderName, apply_seat, decision_picker, list_members, role_seat
from agentnave.models import ProviderOption
from agentnave.orchestration_roles import IMAGE_KIND
from agentnave.seat_fallbacks import SeatFallback, select_with_group_fallback
from agentnave.seat_recommendation import Recommendation, recommend
from agentnave.store import TaskRecord
from agentnave.task_isolation import check_resumed_cwd_not_redirected
from agentnave.task_start import (
    StartArguments,
    apply_task_defaults,
    check_session_account,
    effective_seat,
    is_image_seat,
    uses_random_candidates,
)

if TYPE_CHECKING:
    from agentnave.conversations import Conversations


class Brief(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=32000)
    access: Literal["read", "write"]
    isolation: bool = False


class Dispatch(Brief):
    seat: str | None = Field(None, min_length=1, max_length=128)
    session_id: str | None = Field(None, min_length=1, max_length=256)


@dataclass(frozen=True)
class Target:
    provider: ProviderName
    account: str | None
    options: dict[str, ProviderOption]
    seat: str
    cwd: Path
    resumed: TaskRecord | None
    fallback: SeatFallback | None


def list_seats(spec: SwarmSpec) -> dict[str, object]:
    members = list_members(
        spec.excluded_providers, spec.host, allow_native_subagent=False, queued=True
    )
    catalog = members.orchestration
    seats: list[dict[str, object]] = [
        {
            "seat": key,
            "role": card.role,
            "description": card.description,
            "access": card.access,
            "available": card.available is None,
            "reason": card.reason,
        }
        for key, card in catalog.candidates().items()
        if card.kind != IMAGE_KIND
    ]
    for slot, status in members.review.items():
        if status.configured:
            seats.append(
                {
                    "seat": slot,
                    "access": "read",
                    "available": status.available is None,
                    "reason": status.reason,
                }
            )
    return {"picker": catalog.picker, "allowed_access": spec.allowed_access, "seats": seats}


def check_access(spec: SwarmSpec, brief: Brief) -> None:
    if brief.access == "write" and spec.allowed_access != "write":
        raise SidecarError(
            403, "access_escalation_forbidden", "Read-only parent cannot dispatch writers"
        )


async def choose(spec: SwarmSpec, brief: Brief) -> Recommendation:
    check_access(spec, brief)
    if not decision_picker(spec.host):
        raise ValueError("Use list-seats and choose an explicit seat with picker=boss")
    return await recommend(
        brief.prompt,
        brief.access,
        spec.host,
        spec.excluded_providers,
        isolated=brief.isolation,
        allow_bots=False,
        allow_images=False,
        allow_native_subagent=False,
        queued=True,
    )


def group_session(conversations: Conversations, spec: SwarmSpec, session_id: str) -> TaskRecord:
    """A conversation can contain unrelated native sessions. Match both the run and the thread."""
    state = conversations.records[spec.group_conversation_id].state
    parent = next(t for t in reversed(state.tasks) if t.invocation_id == spec.root_invocation_id)
    parents = {
        t.invocation_id
        for t in state.tasks
        if t.swarm_role == "sub_boss"
        and t.invocation_id
        and (
            t.invocation_id == parent.invocation_id
            or (
                parent.session_id
                and t.session_id == parent.session_id
                and t.provider == parent.provider
                and t.account == parent.account
                and t.cwd == parent.cwd
            )
        )
    }
    task = conversations.resume_task(session_id, None, None, workspace=state.manager_session)
    if (
        not task
        or task.bot
        or task.swarm_role != "worker"
        or task.delegation_depth != 2
        or task.parent_invocation_id not in parents
        or task.root_invocation_id != task.parent_invocation_id
    ):
        raise SidecarError(403, "session_not_in_group", "Use a worker session from this group")
    check_session_account(
        conversations.session_records(session_id),
        session_id,
        cast(ProviderName, task.provider),
        task.account,
    )
    check_resumed_cwd_not_redirected(Path(task.cwd), task)
    if Path(task.cwd).resolve() != spec.cwd_boundary and not task.isolation_owned:
        raise ValueError("Resumed task is outside the group directory")
    return task


def resolve_target(conversations: Conversations, spec: SwarmSpec, req: Dispatch) -> Target:
    check_access(spec, req)
    if bool(req.seat) == bool(req.session_id) or (req.session_id and req.isolation):
        raise ValueError("Pass seat for new work or session_id alone for rework")
    resumed = group_session(conversations, spec, req.session_id) if req.session_id else None
    cwd = Path(resumed.cwd) if resumed else spec.cwd_boundary
    args = StartArguments(None, str(cwd), None, req.seat, req.access)
    fallback = None
    if resumed:
        args.resumed_task = resumed
        args.inherit(resumed)
    else:
        name = req.seat
        assert name
        if is_image_seat(name):
            raise ValueError("Swarm tasks require ordinary seats")
        configured = role_seat(name, spec.host, required=True)
        assert configured
        # Prefer a currently available fallback. If every valid account is busy, wait
        # for a slot at launch. Health, quota, CLI and seat checks still apply.
        for queued in (False, True):
            args.selected, fallback = select_with_group_fallback(
                name,
                configured,
                spec.host,
                spec.excluded_providers,
                access=req.access,
                randomize=uses_random_candidates(name, spec.host),
                allow_native_subagent=False,
                queued=queued,
            )
            if args.selected:
                break
        if not args.selected:
            raise ValueError(f"No usable candidate for {name!r}")
    args.resolve_seat(spec.host, allow_native_subagent=False)
    assert args.provider and args.seat
    accounts.resolve(args.provider, args.account)
    chosen = effective_seat(args, args.seat, spec.host)
    options, seat_applied = apply_seat(chosen, args.provider, {})
    options, _ = apply_task_defaults(
        args.provider,
        args.seat,
        args.apply_history(options),
        seat_applied,
        spec.excluded_providers,
        spec.host,
        chosen,
        args.account,
    )
    provider_health.check(
        conversations.root,
        [(args.provider, args.account, provider_health.model_option(options))],
        resume=resumed is not None,
    )
    return Target(args.provider, args.account, options, args.seat, cwd, resumed, fallback)
