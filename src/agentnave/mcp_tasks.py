"""Agent-only STDIO MCP server for local CLI subagents."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Generator
from contextlib import AbstractAsyncContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from agentnave import accounts, provider_health
from agentnave import mcp_runtime as runtime
from agentnave.account_limits import AccountCapacityError
from agentnave.conversations import (
    Conversations,
    TaskStart,
)
from agentnave.core import InvocationManager, InvocationUpdate, WorkerAskNotice
from agentnave.group import Round
from agentnave.handoff import handoff_dispatch_warning
from agentnave.inbox_events import review_event_key
from agentnave.isolated.repo import is_same_or_subpath
from agentnave.manager_identity import model_warnings
from agentnave.mcp_followup import settle_follow_up
from agentnave.mcp_isolated import (
    IsolationInput,
    attach_unreleased_count,
    refresh_unreleased_count,
    start_isolation_payload,
)
from agentnave.mcp_payloads import (
    CancelPayload,
    InvocationErrorPayload,
    InvocationListItem,
    InvocationListPayload,
    InvocationPayload,
    RoundPayload,
    ScoreTaskPayload,
    ShowRunPayload,
    TaskStartPayload,
    UpdateBlockerPayload,
    WaitPayload,
)
from agentnave.mcp_recommend import (
    recommendation_payload,
)
from agentnave.mcp_reselect import selectable_choices, with_reselection
from agentnave.mcp_runtime import (
    LONG_WAIT_SENTENCE,
    Runtime,
    _active_inbox_waits,
    _active_waits,
    _conversations,
    _manager,
    _review_map,
    _scores,
    _unknown_handle,
    _unreceived,
    invocation_request_error,
    round_payload,
    started_payload,
    update_payload,
)
from agentnave.mcp_wait_tasks import WaitArguments, start_wait_task, wait_task_request
from agentnave.members import (
    ProviderName,
    apply_seat,
    orchestration_enabled,
    role_seat,
    validate_provider_options,
)
from agentnave.models import (
    InvocationRequest,
    InvocationResult,
    ProviderOption,
    validate_invocation_inputs,
)
from agentnave.orchestration_roles import ReviewSeat, ReviewSlot
from agentnave.review_family import (
    Implementer,
    families,
    review_family,
)
from agentnave.review_implementers import workspace_implementers
from agentnave.review_settings import prefer_different_family
from agentnave.review_slots import is_review_slot, resolve_local_slots
from agentnave.score_tasks import ScoreManager
from agentnave.seat_fallbacks import SeatFallback, compact_seat_fallback
from agentnave.seat_recommendation import Recommendation
from agentnave.store import TaskLineage, TaskRecord
from agentnave.task_isolation import (
    check_resumed_cwd_not_redirected,
    needs_resumed_rebuild,
    shares_work_tree,
)
from agentnave.task_start import (
    NativeSeat,
    StartArguments,
    add_write_warning,
    apply_task_defaults,
    effective_seat,
    is_image_seat,
    resolve_requested_seat,
    resolve_start,
    review_role,
    seat_for_resume_apply,
    uses_random_candidates,
)
from agentnave.transport.artifacts import MAX_WAIT_FILE_CONFLICTS, wait_conflicts
from agentnave.transport.packer import Detail
from agentnave.transport.read_api import reading_scope
from agentnave.transport.references import ForwardMode, ForwardSpecs
from agentnave.transport.wait_delivery import (
    DEFAULT_WAIT_DELIVERY,
    WaitDelivery,
    budget_wait,
    mark_round_outputs,
    wait_page,
)
from agentnave.wait_gather import WaitScope, still_running, until_gather_ready

_SUB_BOSS_REVIEW = "Review slots cannot act as sub_boss; use an ordinary seat"


@dataclass
class TaskLaunch:
    """Arguments for starting one new or resumed private task."""

    prompt: str
    provider: ProviderName | None
    cwd: str | None
    session_id: str | None
    provider_options: dict[str, ProviderOption] | None
    conversation_id: str | None
    title: str | None
    role: str | None
    seat: str | None  # the seat to apply, already chosen (never "auto")
    forward: ForwardSpecs | None
    access: Literal["read", "write"] | None
    isolation: IsolationInput | None
    manager_model: str | None
    manager_session_id: str | None
    forward_mode: ForwardMode = "auto"
    isolation_auto: bool = False  # isolation the service added itself, not the boss's request
    account: str | None = None  # explicit; the seat's or the resumed thread's otherwise
    authorized_refs: list[str] | None = None
    enable_worker_channel: bool = False
    sub_boss: bool = False
    swarm_role: Literal["worker", "sub_boss"] | None = None
    explicit_cwd: bool = True
    implementers: list[str] | None = None  # who wrote the change a review slot looks at
    # Where earlier write tasks of the same call run; shared by every task of the call.
    earlier_writers: list[Path] = field(default_factory=list[Path])


# defaults_applied entry of a task whose isolated directory the service asked for.
AUTO_ISOLATION_APPLIED = "isolation (automatic: another write task in this checkout)"


async def _auto_isolated(
    conversations: Conversations, launch: TaskLaunch, arguments: StartArguments
) -> TaskLaunch:
    """A new write task gets its own isolated directory when this boss already has a write task
    in the same checkout: an earlier one of this call, or one still running (ADR-0085). The
    first stays where it was sent; any writable resumed thread (access='write' or omitted)
    refuses to double-write a checkout that another declared write task already owns."""
    if launch.isolation is not None or arguments.access == "read" or arguments.cwd is None:
        return launch
    cwd = Path(arguments.cwd)
    if launch.session_id is not None:
        others = [
            *launch.earlier_writers,
            *conversations.running_writer_cwds(
                launch.manager_session_id,
                exclude_session_id=launch.session_id,
            ),
        ]
        if not others:
            return launch
        resumed = arguments.resumed_task
        if needs_resumed_rebuild(cwd, resumed):
            assert resumed is not None and resumed.isolation_path is not None
            wt_root = Path(resumed.isolation_path)
            conflict = any(is_same_or_subpath(other, wt_root) for other in others)
        else:
            conflict = await asyncio.to_thread(shares_work_tree, cwd, others)
        if conflict:
            raise ValueError(
                "Another write task already owns this checkout; wait for it to finish before "
                "resuming this session here."
            )
        return launch
    if arguments.access != "write":
        return launch
    others = [
        *launch.earlier_writers,
        *conversations.running_writer_cwds(launch.manager_session_id),
    ]
    if not others or not await asyncio.to_thread(shares_work_tree, cwd, others):
        return launch
    return replace(launch, isolation=IsolationInput(), isolation_auto=True)


def _writer_start(
    ctx: Context[Runtime],
    manager_session_id: str | None,
    access: str | None,
    *,
    is_resume: bool = False,
) -> AbstractAsyncContextManager[object]:
    """One boss's write starts (and writable resumes) run one at a time from the shared-checkout
    check until the task is registered, so two concurrent writers cannot both find the checkout
    free. New tasks with omitted access skip this lock so their launch probes stay concurrent."""
    if access != "write" and not (is_resume and access != "read"):
        return nullcontext()
    try:
        key = _conversations(ctx).inbox_key(manager_session_id)
    except ValueError:
        key = None
    return ctx.request_context.lifespan_context.writer_starts[key]


def native_seat_payload(
    seat: str,
    provider: str | None,
    model: str | None,
    effort: str | None,
    *,
    account: str | None = None,
    recommendation: Recommendation | None = None,
    fallback: SeatFallback | None = None,
    error: str | None = None,
    defaults_applied: list[str] | None = None,
    warnings: list[str] | None = None,
) -> TaskStartPayload:
    """Nothing started: the seat is this host's own CLI, so the boss runs it in its subagent."""
    dispatch, guidance, _unmappable = runtime.native_seat_dispatch(runtime.HOST, model, effort)
    payload: TaskStartPayload = {
        "status": "not_started",
        "reason": "native_seat",
        "seat": seat,
        "message": guidance,
        "next": runtime.NATIVE_SEAT_NEXT,
    }
    if dispatch is not None:
        payload["native_dispatch"] = dispatch
    if provider is not None:
        payload["provider"] = provider
    if account is not None:
        payload["account"] = account
    if model:
        payload["model"] = model
    if effort:
        payload["effort"] = effort
    if defaults_applied:
        payload["defaults_applied"] = defaults_applied
    if warnings:
        payload["warnings"] = warnings
    if recommendation is not None:
        payload["recommendation"] = recommendation_payload(recommendation, payload)
    if fallback is not None:
        payload["seat_fallback"] = fallback
    if error is not None:
        payload["error"] = {"code": "native_seat", "message": error}
    return payload


def _select_fallback(
    seat_name: str | None,
    session_id: str | None,
    provider: ProviderName | None,
    provider_options: dict[str, ProviderOption] | None,
    account: str | None = None,
    *,
    access: Literal["read", "write"] | None = None,
    cwd: str | None = None,
    sub_boss: bool = False,
    avoid_families: frozenset[str] = frozenset(),
) -> tuple[ReviewSeat | None, SeatFallback | None]:
    if (
        session_id is not None
        or provider is not None
        or account is not None
        or "model" in (provider_options or {})
    ):
        return None, None
    configured = role_seat(seat_name, runtime.HOST)
    if not configured:
        return None, None
    from agentnave.seat_fallbacks import (
        select_with_group_fallback,
        specialist_fallback_seat,
        unavailable_review_message,
    )

    if is_review_slot(seat_name) and cwd is not None:
        slot = cast(ReviewSlot, seat_name)
        slot_cfg = resolve_local_slots()[slot]
        if problem := unavailable_review_message(
            slot,
            configured,
            runtime.HOST,
            runtime.task_excluded_providers(),
            inherited_from=slot_cfg.inherited_from,
        ):
            raise ValueError(problem)
    if (
        not configured.fallbacks
        and specialist_fallback_seat(seat_name, runtime.HOST, access, sub_boss=sub_boss) is None
    ):
        return None, None
    randomize = uses_random_candidates(seat_name, runtime.HOST)
    return select_with_group_fallback(
        seat_name,
        configured,
        runtime.HOST,
        runtime.task_excluded_providers(),
        access=access,
        sub_boss=sub_boss,
        image=is_image_seat(seat_name),
        randomize=randomize,
        allow_native_subagent=not sub_boss,
        avoid_families=avoid_families,
    )


def check_implementers(
    implementers: list[str] | None, seat: str | None, role: str | None, session_id: str | None
) -> None:
    if implementers is None:
        return
    seat_key, _legacy = resolve_requested_seat(seat, role)
    if not is_review_slot(seat_key):
        raise ValueError("implementers needs a review slot as seat")
    if session_id is not None:
        raise ValueError("implementers applies to a new review; a resumed one keeps its reviewer")


async def _review_implementers(
    conversations: Conversations, launch: TaskLaunch
) -> list[Implementer]:
    """Who wrote the change a new review looks at (ADR-0172)."""
    return await workspace_implementers(
        conversations,
        reading_scope(conversations, launch.manager_session_id),
        launch.implementers or (),
        own=conversations.reading_workspace(launch.manager_session_id),
        cwd=Path(launch.cwd) if launch.cwd is not None else None,
        forwarded=[
            item if isinstance(item, str) else item.message_id for item in launch.forward or ()
        ],
    )


async def _register_task_channel(
    conversations: Conversations,
    launch: TaskLaunch,
    manager_workspace: str | None,
    manager_session_id: str | None,
    isolated_root: Path | None,
    request: InvocationRequest,
    resumed: TaskRecord | None,
) -> tuple[str | None, dict[str, str] | None]:
    if not (launch.sub_boss or launch.enable_worker_channel or launch.authorized_refs):
        return None, None
    import uuid as _uuid

    from agentnave.collab.sidecar import SwarmSpec, build_allowed_refs

    reserved_id = str(_uuid.uuid4())
    allowed_refs = build_allowed_refs(launch.authorized_refs or (), launch.forward or ())
    ws_id = (
        (conversations.task_workspace(resumed) if resumed is not None else None)
        or manager_workspace
        or conversations.new_manager_session(manager_session_id)
        or ""
    )
    spec = None
    if launch.sub_boss:
        spec = SwarmSpec(
            depth=1,
            root_invocation_id=reserved_id,
            group_conversation_id="",
            allowed_access="read" if request.read_only else "write",
            cwd_boundary=request.cwd.resolve(),
            isolated=isolated_root is not None,
            host=runtime.HOST,
            excluded_providers=runtime.task_excluded_providers(),
        )
    worker_env = await conversations.collab.register_worker_channel(
        invocation_id=reserved_id,
        workspace_id=ws_id,
        conversation_id=launch.conversation_id or "",
        allowed_refs=allowed_refs,
        isolated_root=isolated_root,
        resume_session=(request.provider, launch.session_id) if launch.session_id else None,
        swarm=spec,
    )
    if spec:
        conversations.collab.swarm.track(spec, isolated_root, allowed_refs)
    return reserved_id, worker_env


def check_sub_boss_retry(
    conversations: Conversations, conversation_id: str, manager_session_id: str | None
) -> str | None:
    """Only a sessionless, ended lead can be retried as a new run in the same thread."""
    try:
        workspace = conversations.workspace_id(manager_session_id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    record = conversations.load(conversation_id)
    if workspace is None or record is None or record.state.manager_session != workspace:
        raise ToolError("sub_boss retry requires a conversation_id in this workspace.")
    state = record.state
    if state.kind != "task" or not state.tasks or state.tasks[-1].swarm_role != "sub_boss":
        raise ToolError("Only a previous sub_boss can be retried via conversation_id.")
    if conversations.busy(record) or any(t.id in conversations.running_tasks for t in state.tasks):
        raise ToolError("Cannot retry a sub_boss while the conversation is running.")
    if any(t.session_id or t.bot for t in state.tasks):
        raise ToolError("Resume an existing session via session_id only; omit conversation_id.")
    if state.tasks[-1].status not in {"failed", "blocked", "cancelled"}:
        raise ToolError("Only failed, blocked or cancelled sub_boss starts can be retried.")
    return state.tasks[-1].role


@contextmanager
def _retry_guard(conversations: Conversations, launch: TaskLaunch) -> Generator[str | None]:
    if not launch.sub_boss or launch.conversation_id is None:
        yield None
        return
    # Selection and isolation can suspend. Recheck under the same lock start_task uses.
    if conversations.record(launch.conversation_id).lock is not None:
        raise ToolError("Cannot retry a sub_boss while the conversation is busy.")
    # Share the store's idle-release policy: a failed save still needs its lock at close.
    with conversations._writing(launch.conversation_id):  # pyright: ignore[reportPrivateUsage]
        yield check_sub_boss_retry(conversations, launch.conversation_id, launch.manager_session_id)


async def _acquire_and_start_task(
    conversations: Conversations,
    launch: TaskLaunch,
    arguments: StartArguments,
    options: dict[str, Any],
    *,
    explicit_model: bool = False,
) -> tuple[InvocationRequest, TaskStart]:
    provider, cwd = arguments.provider, arguments.cwd
    assert provider is not None and cwd is not None
    access = arguments.access
    isolation = launch.isolation
    manager_session_id = launch.manager_session_id
    manager_workspace = (
        conversations.new_manager_session(manager_session_id)
        if launch.conversation_id is None and launch.session_id is None
        else None
    )
    resumed_acquired = None
    hold = None
    # Before InvocationRequest resolves cwd, which hides a link swapped in below the directory.
    check_resumed_cwd_not_redirected(Path(cwd), arguments.resumed_task)
    if not Path(cwd).is_dir() and arguments.resumed_task is not None:
        validate_invocation_inputs(
            provider, launch.prompt, Path(cwd), launch.session_id, require_cwd_dir=False
        )
        resumed_acquired = await conversations.acquire_resumed_isolation(
            Path(cwd), arguments.resumed_task, manager_session_id
        )
    reserved_id: str | None = None
    try:
        request = InvocationRequest(
            provider=provider,
            prompt=launch.prompt,
            cwd=Path(cwd),
            session_id=launch.session_id,
            provider_options=options,
            read_only=access == "read",
            account=arguments.account,
            swarm_role="sub_boss" if launch.sub_boss else None,
        )
        validate_provider_options(request)
        request = await conversations.probe_launch(request)
        if resumed_acquired is not None:
            assert arguments.resumed_task is not None
            hold = conversations.bind_resumed_isolation(
                request, resumed_acquired, arguments.resumed_task
            )
            resumed_acquired = None
        else:
            try:
                hold = await conversations.acquire_task_isolation(
                    request,
                    manager_session_id,
                    isolation_requested=isolation is not None,
                    isolation_ref=isolation.ref if isolation is not None else None,
                    resumed_task=arguments.resumed_task,
                    manager_workspace=manager_workspace,
                )
            except AccountCapacityError:
                raise  # not an isolation failure: another choice may still start
            except (ValueError, OSError) as exc:
                if not launch.isolation_auto:
                    raise
                # Never fall back to an unisolated start: the directory was meant to be separate.
                raise ToolError(
                    "automatic isolation failed (another write task of this supervisor works in this "
                    f"checkout): {exc}"
                ) from exc
        isolated_root = Path(hold.info.path) if hold.info is not None else None
        reserved_id, worker_env = await _register_task_channel(
            conversations,
            launch,
            manager_workspace,
            manager_session_id,
            isolated_root,
            hold.request,
            arguments.resumed_task,
        )
        with _retry_guard(conversations, launch) as previous_role:
            started = conversations.start_task(
                request,
                launch.title,
                launch.conversation_id,
                manager_model=launch.manager_model,
                manager_session_id=manager_session_id,
                role=arguments.role if arguments.role is not None else previous_role,
                seat=arguments.seat,
                forward=launch.forward,
                forward_mode=launch.forward_mode,
                access=access,
                isolation_requested=isolation is not None,
                isolation_ref=isolation.ref if isolation is not None else None,
                hold=hold,
                manager_workspace=manager_workspace,
                reserved_id=reserved_id,
                worker_channel_env=worker_env,
                lineage=TaskLineage(reserved_id, reserved_id, 1, swarm_role="sub_boss")
                if reserved_id and launch.sub_boss
                else None,
                on_turn_complete=conversations.collab.swarm.turn_complete
                if launch.sub_boss
                else None,
                explicit_model=explicit_model,
            )
        if reserved_id is not None:
            actual_ws = conversations.records[started.conversation_id].state.manager_session
            if launch.sub_boss:
                conversations.collab.swarm.bind(reserved_id, started.conversation_id, actual_ws)
            conversations.collab.sidecar.bind_conversation(
                started.invocation_id, started.conversation_id, workspace_id=actual_ws
            )
    except BaseException:
        if reserved_id is not None:
            conversations.collab.swarm.forget(reserved_id)
            conversations.collab.revoke_worker_channel(reserved_id)
        if hold is not None:
            await conversations.give_back_isolation(hold)
        elif resumed_acquired is not None:
            await conversations.give_back_resumed(resumed_acquired)
        raise
    return request, started


async def launch_task(ctx: Context[Runtime], launch: TaskLaunch) -> TaskStartPayload:
    """_launch_once, choosing again when the chosen account filled up meanwhile."""
    seat_key, _legacy = resolve_requested_seat(launch.seat, launch.role)
    choices = selectable_choices(
        seat_key or "",
        runtime.HOST,
        access=launch.access,
        sub_boss=launch.sub_boss,
        explicit=launch.session_id is not None
        or launch.provider is not None
        or launch.account is not None
        or "model" in (launch.provider_options or {}),
    )
    return await with_reselection(lambda: _launch_once(ctx, launch), choices)


async def _launch_once(ctx: Context[Runtime], launch: TaskLaunch) -> TaskStartPayload:
    """Resolve the seat and defaults, acquire isolation, start the task and describe it.

    The shared start path for single and batch dispatch; failures are ToolErrors. A seat
    native to this host starts nothing and comes back as a not_started receipt before any
    isolated directory is made."""
    manager = _manager(ctx)
    provider, cwd, session_id = launch.provider, launch.cwd, launch.session_id
    provider_options = launch.provider_options
    role, requested, access = launch.role, launch.seat, launch.access
    manager_session_id = launch.manager_session_id
    seat_applied: list[str] = []
    fallback = None
    new_review = False
    prefer_family = True
    implementers: list[Implementer] = []
    reviewer_named = (
        provider is not None or launch.account is not None or "model" in (provider_options or {})
    )
    conversations = _conversations(ctx)
    try:
        arguments = StartArguments(
            provider,
            cwd,
            role,
            requested,
            access,
            account=launch.account,
        )
        seat_key, _legacy = resolve_requested_seat(requested, role)
        if launch.sub_boss and is_review_slot(seat_key):
            raise ValueError(_SUB_BOSS_REVIEW)
        check_implementers(launch.implementers, requested, role, session_id)
        new_review = is_review_slot(seat_key) and session_id is None
        if new_review:
            # A named reviewer is never reordered, so the switch has no say in it.
            prefer_family = reviewer_named or prefer_different_family()
            implementers = await _review_implementers(conversations, launch)
        arguments.selected, fallback = _select_fallback(
            seat_key,
            session_id,
            provider,
            provider_options,
            launch.account,
            cwd=cwd,
            access=access,
            sub_boss=launch.sub_boss,
            avoid_families=families(implementers) if prefer_family else frozenset(),
        )
        arguments = resolve_start(
            arguments,
            conversations,
            runtime.HOST,
            session_id,
            manager_session_id,
            provider_options,
            allow_native_subagent=not launch.sub_boss,
            explicit_cwd=launch.explicit_cwd,
            swarm_role=launch.swarm_role,
        )
        effective_sub_boss = launch.sub_boss or (
            launch.swarm_role is None
            and arguments.resumed_task is not None
            and arguments.resumed_task.swarm_role == "sub_boss"
        )
        if effective_sub_boss and not launch.sub_boss:
            launch = replace(launch, sub_boss=True)
        if launch.sub_boss:
            if runtime.current_t3_mode(runtime.HOST) != "none" or not orchestration_enabled(
                runtime.HOST
            ):
                raise ValueError(
                    "sub_boss requires active non-T3 dispatch (unavailable when off or meetings-only)"
                )
            if is_review_slot(arguments.seat):  # inherited from the resumed session
                raise ValueError(_SUB_BOSS_REVIEW)
            if is_image_seat(arguments.seat):
                raise ValueError("Image seats cannot act as sub_boss")
            if arguments.access is None:
                raise ValueError("sub_boss requires read or write access")
    except NativeSeat as exc:
        native = native_seat_payload(
            exc.name,
            exc.seat.provider,
            exc.seat.model,
            exc.seat.effort,
            account=exc.seat.account,
            fallback=fallback,
            defaults_applied=exc.defaults_applied,
            warnings=exc.warnings,
        )
        if new_review:
            native["review_family"] = review_family(
                exc.seat.model, implementers, named=reviewer_named, prefer=prefer_family
            )
        return native
    except (ValueError, OSError) as exc:
        raise ToolError(str(exc)) from exc
    provider = arguments.provider
    assert provider is not None
    role, chosen_seat, access = arguments.role, arguments.seat, arguments.access
    seat_name = chosen_seat or review_role(role)
    try:
        seat = effective_seat(arguments, seat_name, runtime.HOST)
        accounts.resolve(provider, arguments.account)
        caller_options = dict(provider_options or {})
        arguments.explicit_profile = "profile" in caller_options
        if session_id is not None and arguments.explicit_model and "model" not in caller_options:
            caller_options = arguments.apply_history(caller_options, seat, runtime.HOST)
        caller_options = arguments.keep_fast_off(caller_options, seat)
        seat_for_apply = seat_for_resume_apply(seat, provider, arguments, session_id is not None)
        options, seat_applied = apply_seat(seat_for_apply, provider, caller_options)
        options = arguments.apply_history(options, seat_for_apply, runtime.HOST)
        if provider == "acp" and "profile" not in options:
            from agentnave.acp_profiles import resolve_acp_profile

            if (resolved_profile := resolve_acp_profile(None)) is not None:
                options["profile"] = resolved_profile.id
        options, _defaults_applied = apply_task_defaults(
            provider,
            seat_name,
            options,
            seat_applied,
            runtime.task_excluded_providers(),
            runtime.HOST,
            seat,
            arguments.account,
        )
        provider_health.check(
            conversations.root,
            [(provider, arguments.account, provider_health.model_option(options))],
            resume=session_id is not None,
        )
        explicit_model = ("model" in (provider_options or {})) or arguments.explicit_model
        async with _writer_start(
            ctx, launch.manager_session_id, access, is_resume=session_id is not None
        ):
            launch = await _auto_isolated(conversations, launch, arguments)
            request, started = await _acquire_and_start_task(
                conversations, launch, arguments, options, explicit_model=explicit_model
            )
        if access == "write":
            isolated = started.isolation
            launch.earlier_writers.append(
                Path(isolated.cwd) if isolated is not None else request.cwd
            )
    except KeyError as exc:
        raise ToolError("Unknown conversation_id; use list.") from exc
    except AccountCapacityError:
        raise  # launch_task chooses again or reports it
    except ValueError as exc:
        error = invocation_request_error(provider, exc)
        if seat_applied:
            raise ToolError(
                f"{error} App defaults applied: {(seat_name or '').strip()!r} seat "
                f"({', '.join(seat_applied)})."
            ) from exc
        raise error from exc
    except OSError as exc:
        raise ToolError(
            f"Unable to prepare or save the task: {exc}. Check permissions and free disk "
            "space for the cwd and the AgentNave data directory, then retry; call list "
            "first to confirm the task was not started before dispatching it again."
        ) from exc
    # Successful start_agent receipts keep only substantive changes/compatibility notes
    # (auto-isolation, review alias/fresh-thread notes, a resumed thread's kept effort or speed)
    # and omit routine internal defaults.
    substantive_defaults = [*arguments.review_notes, *arguments.kept_notes]
    if launch.isolation_auto:
        substantive_defaults.append(AUTO_ISOLATION_APPLIED)
    payload = await _task_start_payload(
        ctx,
        manager,
        request,
        started,
        access,
        substantive_defaults,
        extra_warnings=arguments.warnings,
    )
    if fallback is not None:
        payload["seat_fallback"] = compact_seat_fallback(fallback)
    if new_review:
        payload["review_family"] = review_family(
            str(request.provider_options.get("model", "")),
            implementers,
            named=reviewer_named,
            prefer=prefer_family,
        )
    return payload


async def _task_start_payload(
    ctx: Context[Runtime],
    manager: InvocationManager,
    request: InvocationRequest,
    started: TaskStart,
    access: Literal["read", "write"] | None,
    defaults: list[str],
    *,
    extra_warnings: list[str] | None = None,
) -> TaskStartPayload:
    conversations = _conversations(ctx)
    exec_request = (
        replace(request, cwd=Path(started.isolation.cwd))
        if started.isolation is not None
        else request
    )
    payload: TaskStartPayload = {
        **started_payload(started.invocation_id, request, defaults),
        "conversation_id": started.conversation_id,
        "access": started.access,
        "supports_steer": manager.supports_steer(started.invocation_id),
    }
    if started.isolation is not None:
        payload["isolation"] = start_isolation_payload(started.isolation)
    if identity := conversations.task_identity(started.invocation_id):
        payload["identity"] = identity
    record_state = conversations.records[started.conversation_id].state
    warnings = model_warnings(
        conversations.host,
        record_state.tasks[-1],
        record_state.manager_session,
        conversations.model_warned,
    )
    warnings.extend(
        handoff_dispatch_warning(
            conversations, record_state.manager_session, current_task=record_state.tasks[-1]
        )
    )
    warnings.extend(started.warnings)
    if extra_warnings:
        warnings.extend(extra_warnings)
    warnings.extend(
        accounts.dispatch_warnings(conversations.host, [(request.provider, request.account)])
    )
    if started.isolation is not None:
        warnings.extend(started.isolation.warnings)
        if not started.isolation.instructions_applied:
            warnings.append(
                "Isolated directory instructions were not added: a path contains control characters."
            )
    add_write_warning(
        warnings,
        manager,
        exec_request,
        started.invocation_id,
        access,
        isolation=started.isolation,
        # A snapshot: worker threads add and drop leases while this reads.
        own_lease_paths=tuple(conversations.active_lease_paths),
    )
    await attach_unreleased_count(payload, warnings, conversations, record_state.manager_session)
    if warnings:
        payload["warnings"] = warnings
    return payload


async def waited_dispatch[P: (TaskStartPayload, ShowRunPayload)](
    payload: P,
    handle: str,
    wait_now: bool,
    manager_session_id: str | None,
    ctx: Context[Runtime],
) -> P:
    """Point a dispatch at wait, or run that wait now when asked (ADR-0064)."""
    conversations = _conversations(ctx)
    boss_key = conversations.boss_key_of(manager_session_id)
    if not wait_now:
        ctx.request_context.lifespan_context.refresh_inbox()
        if unreceived := _unreceived(conversations, manager_session_id):
            payload["unreceived"] = unreceived
        payload["next"] = runtime.wait_guidance(ctx=ctx, boss_key=boss_key)
        return payload
    waited = await _receive([handle], True, runtime.WAIT_SECONDS, manager_session_id, ctx)
    await finish_wait(
        waited, ids=[handle], seq=None, manager_session_id=manager_session_id, ctx=ctx
    )
    payload["wait"] = waited
    if unreceived := _unreceived(conversations, manager_session_id):
        payload["unreceived"] = unreceived
    if not waited["all_finished"] or any(conversations.inbox(manager_session_id)):
        payload["next"] = runtime.wait_guidance(again=True, ctx=ctx, boss_key=boss_key)
    else:
        runtime.clear_wait_guidance(ctx, boss_key)
    if "conversation_id" in payload:
        await refresh_unreleased_count(
            cast(TaskStartPayload, payload), conversations, manager_session_id
        )
    budget_wait(
        waited,
        DEFAULT_WAIT_DELIVERY,
        manager_session_id,
        ctx,
        outer=cast(dict[str, object], payload),
    )
    return payload


def _known_round(ctx: Context[Runtime], handle: str) -> bool:
    try:
        _conversations(ctx).round(handle)
    except KeyError:
        return False
    return True


def _known_invocation(manager: InvocationManager, handle: str) -> bool:
    try:
        manager.snapshot(handle)
    except KeyError:
        return False
    return True


async def _ready_handles(
    manager: InvocationManager,
    conversations: Conversations,
    invocation_ids: list[str],
    round_ids: list[str],
    timeout_seconds: float,
) -> tuple[
    dict[str, InvocationUpdate],
    dict[str, tuple[Round, str | None]],
]:
    """Wait until any handle is ready, then collect every handle ready at that moment."""

    def ready(found: tuple[Round, str | None]) -> bool:
        return found[0].finished or found[1] is not None

    invocations: asyncio.Task[dict[str, InvocationUpdate]] | None = None
    if invocation_ids:
        invocations = asyncio.create_task(manager.wait_for_any(invocation_ids, timeout_seconds))
    rounds = {
        item: asyncio.create_task(conversations.wait(item, timeout_seconds)) for item in round_ids
    }
    waiters: list[asyncio.Task[Any]] = [
        task for task in (invocations, *rounds.values()) if task is not None
    ]
    try:
        if waiters:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waiters:
            task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
    # A finished waiter already consumed what it reports; poll only the ones cut short.
    ready_invocations: dict[str, InvocationUpdate] = {}
    if invocations is not None:
        ready_invocations = (
            await manager.wait_for_any(invocation_ids, 0)
            if invocations.cancelled()
            else invocations.result()
        )
    ready_rounds: dict[str, tuple[Round, str | None]] = {}
    for item, task in rounds.items():
        found = await conversations.wait(item, 0) if task.cancelled() else task.result()
        if ready(found):
            ready_rounds[item] = found
    return ready_invocations, ready_rounds


async def _ready_all_handles(
    manager: InvocationManager,
    conversations: Conversations,
    scores: ScoreManager,
    invocation_ids: list[str],
    round_ids: list[str],
    score_ids: list[str],
    timeout_seconds: float,
) -> tuple[
    dict[str, InvocationUpdate],
    dict[str, tuple[Round, str | None]],
    set[str],
]:
    if not score_ids:
        ready_invocations, ready_rounds = await _ready_handles(
            manager, conversations, invocation_ids, round_ids, timeout_seconds
        )
        return ready_invocations, ready_rounds, set()
    base_task: (
        asyncio.Task[tuple[dict[str, InvocationUpdate], dict[str, tuple[Round, str | None]]]] | None
    ) = (
        asyncio.create_task(
            _ready_handles(manager, conversations, invocation_ids, round_ids, timeout_seconds)
        )
        if invocation_ids or round_ids
        else None
    )
    score_waiters = {
        item: asyncio.create_task(scores.wait(item, timeout_seconds)) for item in score_ids
    }
    waiters: list[asyncio.Task[Any]] = [
        task for task in (base_task, *score_waiters.values()) if task is not None
    ]
    try:
        if waiters:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waiters:
            task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
    ready_invocations: dict[str, InvocationUpdate] = {}
    ready_rounds: dict[str, tuple[Round, str | None]] = {}
    if base_task is not None:
        ready_invocations, ready_rounds = (
            await _ready_handles(manager, conversations, invocation_ids, round_ids, 0)
            if base_task.cancelled()
            else base_task.result()
        )
    ready_scores: set[str] = set()
    for item, task in score_waiters.items():
        done = await scores.wait(item, 0) if task.cancelled() else task.result()
        if done:
            ready_scores.add(item)
    return ready_invocations, ready_rounds, ready_scores


async def wait(
    ids: Annotated[
        list[str] | None,
        Field(
            description=(
                "Distinct invocation_ids/round_ids/score_ids; omit for this supervisor chat's inbox (requires explicit or host-injected chat identity)."
            ),
        ),
    ] = None,
    include_output: Annotated[
        bool,
        Field(
            description="false omits bodies and progress heads but still receives ready results, including answers under review."
        ),
    ] = True,
    wait_seconds: Annotated[
        Literal[0, 270, 1500] | None,
        Field(
            description=(
                "Omit to wait up to 270s. "
                + LONG_WAIT_SENTENCE
                + "0 checks progress without waiting for completion and includes public progress heads; ready results are still received; no value stops work."
            ),
        ),
    ] = None,
    manager_session_id: Annotated[
        str | None,
        Field(
            description=(
                "Supervisor chat identity for the inbox; required unless host-injected. Ignored with ids; see MCP identity instructions."
            ),
        ),
    ] = None,
    seq: Annotated[
        int | None,
        Field(
            ge=0,
            description=(
                "Optional call sequence: start at 1 and increment on each wait so legitimate repeated waits have distinct arguments. "
                "Echoed in the reply; no deduplication, replay or ordering enforcement."
            ),
        ),
    ] = None,
    detail: Annotated[
        Detail,
        Field(
            description="auto/full try complete inline bodies; card/outline put bodies in attachments."
        ),
    ] = "auto",
    max_output_chars: Annotated[
        int | None,
        Field(
            ge=1,
            description="Optional limit on body characters per page.",
        ),
    ] = None,
    cursor: Annotated[
        str | None,
        Field(
            description=(
                "Continuation from an earlier wait. Pass the same "
                "manager_session_id if the earlier wait used one."
            )
        ),
    ] = None,
    gather: Annotated[
        bool,
        Field(
            description=(
                "true waits for the whole batch: return only when every handle in scope has "
                "ended, one needs a decision (prompt_pending, worker_ask_pending, review_needed), "
                "or one went wrong (execution_blocked, seat_lost, failed/blocked end, scoring "
                "error); normal ends of part of the batch stay queued. wait_seconds=0 is "
                "unchanged. Not with cursor."
            )
        ),
    ] = False,
    *,
    ctx: Context[Runtime],
) -> WaitPayload:
    """Receive ready task updates and meeting rounds, returning when any is ready; follow receipt
    next for this host's wait mode, and remember succeeded/all_finished do not mean done—verify
    artifacts and handle follow_up before reporting.

    Inbox: omit ids, pass this chat's manager_session_id, increment seq per call.
    Independent leads: gather=false. Inbox gather=true includes later dispatches.
    Per wave: wait(ids=[...], gather=true) with that wave's IDs.
    Continue with pending_ids; finished ids reread results.
    follow_up (inbox wait at all_finished): earlier non-succeeded ends and unreleased isolated
    dirs (merge and release via isolated_dirs), each listed once; handle before reporting.

    ready: handle each item's reason first. prompt_pending -> answer_prompt once (still running).
    execution_blocked -> still running, once per category. review_needed -> decide_answers before
    waiting again. seat_lost -> failed/blocked seat while peers run; retry via
    run_round.retry_seats. wait_elapsed: activity only; follow next. nothing_pending: inbox empty.
    already_waiting: another blocking inbox wait is active; collect there (wait_seconds=0 checks
    progress).

    wait_seconds=0 and include_output=false still receive ready items; only 0 includes running
    public progress heads and age. Inbox ends and round answers arrive once; output_returned means
    use read_conversation. Task reports arrive in full or in numbered original-text parts. Follow
    next until no cursor remains, even when tasks have finished. Card/outline use attachment_path.
    file_conflicts lists at most 5 overlapping paths with file_conflicts_total (never paged via
    cursor); inspect remaining overlaps with read_conversation(mode="artifacts") or git diff in
    the isolated directories.
    For an expired process cursor use read_conversation with the saved message_id or workspace history.
    Unknown/expired/duplicate ids reject the whole call.
    """
    delivery = WaitDelivery(detail, max_output_chars)
    if cursor is not None:
        if gather:
            raise ToolError("cursor only reads the rest of an earlier wait; omit gather.")
        try:
            return wait_page(ctx, manager_session_id, cursor, seq)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
    if wait_seconds == 1500 and not runtime.long_wait_enabled():
        raise ToolError(
            "wait_seconds=1500 is only available in sessions with background long waits enabled; "
            "use 0 or 270."
        )
    request = wait_task_request()
    if request is not None and wait_seconds != 0:
        # A task-capable host waits in the background: scan once, and only if nothing is ready
        # yet hand it a wait task that collects on a later tasks/get (ADR-0131).
        payload = await probe_wait(
            ids,
            include_output,
            wait_seconds,
            manager_session_id,
            ctx,
            gather=gather,
            attach_next=False,
        )
        if payload["reason"] == "wait_elapsed":
            request.task = start_wait_task(
                ctx,
                WaitArguments(
                    ids,
                    include_output,
                    wait_seconds,
                    manager_session_id,
                    seq,
                    delivery,
                    gather=gather,
                ),
            )
            return payload
        if payload["reason"] == "ready":
            _attach_wait_next(
                payload,
                conversations=_conversations(ctx),
                scores=_scores(ctx),
                ids=ids,
                manager_session_id=manager_session_id,
                ctx=ctx,
                gather=gather,
            )
    else:
        payload = await _receive(
            ids, include_output, wait_seconds, manager_session_id, ctx, gather=gather
        )
    await finish_wait(payload, ids=ids, seq=seq, manager_session_id=manager_session_id, ctx=ctx)
    budget_wait(payload, delivery, manager_session_id, ctx)
    return payload


async def finish_wait(
    payload: WaitPayload,
    *,
    ids: list[str] | None,
    seq: int | None,
    manager_session_id: str | None,
    ctx: Context[Runtime],
) -> WaitPayload:
    """Close a wait that returns to the boss: follow-up list, inbox snapshot and seq."""
    await settle_follow_up(
        _conversations(ctx), payload, inbox=ids is None, manager_session_id=manager_session_id
    )
    handles = (
        {item["invocation_id"] for item in payload["updates"]}
        | set(payload["pending_ids"])
        | set(ids or ())
    )
    if conflicts := await wait_conflicts(_conversations(ctx), handles, receipt_id=id(payload)):
        payload["file_conflicts_total"] = len(conflicts)
        payload["file_conflicts"] = conflicts[:MAX_WAIT_FILE_CONFLICTS]
    ctx.request_context.lifespan_context.refresh_inbox()
    if seq is not None:
        payload["seq"] = seq
        # Only blocking guidance asks for another wait; push, watch and already-waiting do not.
        next_step = payload.get("next")
        if next_step is not None and (
            next_step.startswith(_BATCH_WAIT_AGAIN) or runtime.blocking_wait_again(next_step)
        ):
            payload["next"] = f"{next_step} Next wait: seq={seq + 1}."
    return payload


async def probe_wait(
    ids: list[str] | None,
    include_output: bool,
    wait_seconds: Literal[270, 1500] | None,
    manager_session_id: str | None,
    ctx: Context[Runtime],
    *,
    gather: bool = False,
    attach_next: bool = True,
) -> WaitPayload:
    """One non-blocking pass of a blocking wait: what it would return right now, consuming
    only what it returns. Pass `attach_next=False` when a wait_elapsed result will be discarded
    so full wait guidance is not marked as sent prematurely."""
    return await _receive(
        ids,
        include_output,
        wait_seconds,
        manager_session_id,
        ctx,
        window=0.0,
        gather=gather,
        attach_next=attach_next,
    )


def _already_waiting_payload(pending_ids: list[str]) -> WaitPayload:
    return {
        "reason": "already_waiting",
        "pending_ids": pending_ids,
        "all_finished": False,
        "updates": [],
        "rounds": [],
        "next": runtime.already_waiting_next(),
    }


def _nothing_pending_payload() -> WaitPayload:
    return {
        "reason": "nothing_pending",
        "pending_ids": [],
        "all_finished": True,
        "updates": [],
        "rounds": [],
    }


def _explicit_handles(
    manager: InvocationManager,
    conversations: Conversations,
    ids: list[str],
    scores: ScoreManager | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Split explicit wait ids into task invocations, rounds, and score jobs."""
    if not ids:
        raise ToolError("ids must list at least one handle, or be omitted for the inbox.")
    if len(set(ids)) != len(ids):
        raise ToolError("ids must not repeat. Correct the list and retry.")
    invocation_ids: list[str] = []
    round_ids: list[str] = []
    score_ids: list[str] = []
    for handle in ids:
        if _known_invocation(manager, handle):
            invocation_ids.append(handle)
            continue
        if scores is not None and scores.known(handle):
            score_ids.append(handle)
            continue
        try:
            conversations.round(handle)
        except KeyError as exc:
            raise _unknown_handle(handle) from exc
        round_ids.append(handle)
    return invocation_ids, round_ids, score_ids


def _explicit_wait_workspaces(
    conversations: Conversations,
    invocation_ids: list[str],
    round_ids: list[str],
    manager_session_id: str | None,
) -> set[str | None]:
    try:
        caller = conversations.inbox_key(manager_session_id)
    except ValueError:
        caller = None
    if caller is not None:
        return {caller}
    workspaces: set[str | None] = set()
    by_invocation = conversations.invocation_workspaces()
    for handle in invocation_ids:
        if handle in by_invocation:
            workspaces.add(by_invocation[handle])
    for handle in round_ids:
        try:
            round_ = conversations.round(handle)
        except KeyError:
            continue
        record = conversations.records.get(round_.group.id)
        if record is not None:
            workspaces.add(record.state.manager_session)
    return workspaces


@dataclass(frozen=True)
class BlockingWaitKeys:
    """Where a blocking wait is registered: the chat's inbox, or the workspaces of its ids."""

    blocking_inbox: bool
    inbox_key: str | None
    explicit_wait_keys: frozenset[str | None]


def blocking_wait_keys(
    ctx: Context[Runtime], ids: list[str] | None, manager_session_id: str | None
) -> BlockingWaitKeys:
    """The registration a blocking wait over these ids makes, as _receive computes it."""
    conversations = _conversations(ctx)
    if ids is None:
        return BlockingWaitKeys(True, conversations.inbox_key(manager_session_id), frozenset())
    invocation_ids, round_ids, _score_ids = _explicit_handles(
        _manager(ctx), conversations, ids, _scores(ctx)
    )
    workspaces = _explicit_wait_workspaces(
        conversations, invocation_ids, round_ids, manager_session_id
    )
    return BlockingWaitKeys(False, None, frozenset(workspaces))


def inbox_wait_active(ctx: Context[Runtime], keys: BlockingWaitKeys) -> bool:
    """Whether another blocking inbox wait already holds this chat's inbox."""
    return keys.blocking_inbox and keys.inbox_key in _active_inbox_waits(ctx)


def hold_blocking_wait(ctx: Context[Runtime], keys: BlockingWaitKeys) -> Callable[[], None]:
    """Register a blocking wait (already_waiting, tray badge) and return its release."""
    state = ctx.request_context.lifespan_context
    active_inbox_waits = _active_inbox_waits(ctx)
    active_waits = _active_waits(ctx)
    if keys.blocking_inbox:
        active_inbox_waits.add(keys.inbox_key)
        state.refresh_inbox()
    elif keys.explicit_wait_keys:
        for workspace in keys.explicit_wait_keys:
            active_waits[workspace] += 1
        state.refresh_inbox()

    def release() -> None:
        if keys.blocking_inbox:
            active_inbox_waits.discard(keys.inbox_key)
        for workspace in keys.explicit_wait_keys:
            active_waits[workspace] -= 1
            if active_waits[workspace] <= 0:
                del active_waits[workspace]
        state.refresh_inbox()

    return release


@contextmanager
def _track_blocking_wait(
    ctx: Context[Runtime],
    *,
    blocking_inbox: bool,
    inbox_key: str | None,
    explicit_wait_keys: set[str | None],
) -> Generator[None]:
    release = hold_blocking_wait(
        ctx, BlockingWaitKeys(blocking_inbox, inbox_key, frozenset(explicit_wait_keys))
    )
    try:
        yield
    finally:
        release()


def _wait_window(wait_seconds: Literal[0, 270, 1500] | None, window: float | None) -> float:
    """Resolve the blocking wait duration; a given window is a wait task's non-blocking pass."""
    if window is not None:
        return window
    if wait_seconds is None:
        # A long-wait session already decided this call runs in the background (ADR-0084).
        return float(
            runtime.LONG_WAIT_SECONDS if runtime.long_wait_enabled() else runtime.WAIT_SECONDS
        )
    return float(wait_seconds)


def _drop_stale_worker_asks(
    conversations: Conversations, ready: dict[str, InvocationUpdate]
) -> dict[str, InvocationUpdate]:
    """Drop WorkerAskNotice entries whose turn already closed before receipt assembly (ADR-0146)."""
    sidecar = conversations.collab.sidecar
    return {
        handle: update
        for handle, update in ready.items()
        if not isinstance(update, WorkerAskNotice)
        or sidecar.accepts_ask_reply(handle, update.ask_id)
    }


async def _receive(
    ids: list[str] | None,
    include_output: bool,
    wait_seconds: Literal[0, 270, 1500] | None,
    manager_session_id: str | None,
    ctx: Context[Runtime],
    *,
    window: float | None = None,
    gather: bool = False,
    attach_next: bool = True,
) -> WaitPayload:
    manager = _manager(ctx)
    conversations = _conversations(ctx)
    scores = _scores(ctx)
    invocation_ids: list[str] = []
    round_ids: list[str] = []
    score_ids: list[str] = []
    inbox_key: str | None = None
    active_inbox_waits = _active_inbox_waits(ctx)
    blocking_inbox = ids is None and wait_seconds != 0
    explicit_wait_keys: set[str | None] = set()
    if ids is None:
        try:
            inbox_key = conversations.inbox_key(manager_session_id)
            invocation_ids, round_ids = conversations.inbox(manager_session_id)
            score_ids = scores.inbox(inbox_key)
        except ValueError as exc:
            raise ToolError(f"{exc}. Correct and retry.") from exc
        if blocking_inbox and inbox_key in active_inbox_waits:
            return _already_waiting_payload([*invocation_ids, *round_ids, *score_ids])
        if not invocation_ids and not round_ids and not score_ids:
            runtime.clear_wait_guidance(ctx, conversations.boss_key_of(manager_session_id))
            return _nothing_pending_payload()
    else:
        invocation_ids, round_ids, score_ids = _explicit_handles(
            manager, conversations, ids, scores
        )
        if wait_seconds != 0:
            explicit_wait_keys = _explicit_wait_workspaces(
                conversations, invocation_ids, round_ids, manager_session_id
            )
    resolved_window = _wait_window(wait_seconds, window)
    deadline = time.monotonic() + resolved_window
    gathering = gather and wait_seconds != 0
    with _track_blocking_wait(
        ctx,
        blocking_inbox=blocking_inbox,
        inbox_key=inbox_key,
        explicit_wait_keys=explicit_wait_keys,
    ):
        while True:
            timeout = min(resolved_window, max(0.0, deadline - time.monotonic()))
            if blocking_inbox:
                # Re-check the inbox periodically so tasks dispatched mid-wait are received here.
                timeout = min(timeout, float(runtime.INBOX_WAIT_SLICE_SECONDS))
            if gathering:
                state = ctx.request_context.lifespan_context
                ready = await until_gather_ready(state, ids, manager_session_id, deadline)
                if ids is None:
                    invocation_ids, round_ids = conversations.inbox(manager_session_id)
                    score_ids = scores.inbox(inbox_key)
                    if not invocation_ids and not round_ids and not score_ids:
                        return _nothing_pending_payload()
                if not ready:
                    ready_invocations, ready_rounds, ready_scores = {}, {}, set[str]()
                    break
                timeout = 0.0  # the batch is ready: collect everything ready right now
            ready_invocations, ready_rounds, ready_scores = await _ready_all_handles(
                manager,
                conversations,
                scores,
                invocation_ids,
                round_ids,
                score_ids,
                timeout,
            )
            if ids is not None:
                for handle, update in ready_invocations.items():
                    if isinstance(update, InvocationResult):
                        await conversations.wait_settled(handle)
                had_ready = bool(ready_invocations)
                ready_invocations = _drop_stale_worker_asks(conversations, ready_invocations)
                if (
                    not had_ready
                    or ready_invocations
                    or ready_rounds
                    or ready_scores
                    or time.monotonic() >= deadline
                ):
                    break
                continue
            had_ready = bool(ready_invocations or ready_rounds or ready_scores)
            for handle, update in ready_invocations.items():
                if isinstance(update, InvocationResult):
                    await conversations.wait_settled(handle)
            # Re-filter AFTER wait_settled so nothing awaits between filtering and marking
            # delivered_tasks inside _wait_payload (prevents duplicate delivery across concurrent waits).
            ready_invocations = _drop_stale_worker_asks(
                conversations,
                {
                    handle: update
                    for handle, update in ready_invocations.items()
                    if handle not in conversations.delivered_tasks
                },
            )
            ready_rounds = {
                handle: found
                for handle, found in ready_rounds.items()
                if handle not in conversations.delivered_rounds
            }
            ready_scores = {handle for handle in ready_scores if not scores.delivered(handle)}
            if (
                ready_invocations
                or ready_rounds
                or ready_scores
                or (gathering and not had_ready)  # a gather wake that found nothing to take ends
                or time.monotonic() >= deadline
            ):
                break
            invocation_ids, round_ids = conversations.inbox(manager_session_id)
            score_ids = scores.inbox(inbox_key)
            if not invocation_ids and not round_ids and not score_ids:
                return _nothing_pending_payload()
        if gathering and not (ready_invocations or ready_rounds or ready_scores):
            # Mid-batch: show only what still works and leave every normal end queued.
            running = still_running(
                conversations, WaitScope(invocation_ids, round_ids, score_ids), scores
            )
            invocation_ids, round_ids, score_ids = running.tasks, running.rounds, running.scores
        wait_results = _WaitResults(
            invocation_ids, round_ids, score_ids, ready_invocations, ready_rounds, ready_scores
        )
        already_waiting_override = (
            ids is None and wait_seconds == 0 and inbox_key in active_inbox_waits
        )
        payload, delivered_reviews = _wait_payload(
            manager,
            conversations,
            wait_results,
            ids,
            include_output,
            wait_seconds,
            manager_session_id,
            ctx,
            gather=gather,
            attach_next=attach_next and not already_waiting_override,
        )
        if payload["reason"] == "ready":
            bosses = _delivered_bosses(conversations, manager_session_id, wait_results)
            if bosses:
                ctx.request_context.lifespan_context.mark_inbox_delivered(bosses, delivered_reviews)
        if already_waiting_override and payload["pending_ids"]:
            payload["next"] = runtime.already_waiting_next()
        return payload


def _handle_boss_key(conversations: Conversations, handle: str) -> str | None:
    owners = conversations._bosses  # pyright: ignore[reportPrivateUsage]
    workspace = conversations.invocation_workspaces().get(handle)
    if workspace is None:
        try:
            round_ = conversations.round(handle)
        except KeyError:
            return None
        record = conversations.records.get(round_.group.id)
        workspace = record.state.manager_session if record is not None else None
    if workspace is None:
        return None
    owner = owners.get(workspace)
    return owner[0] if owner is not None else None


def _wait_boss_key(
    conversations: Conversations, manager_session_id: str | None, handles: list[str]
) -> str | None:
    if boss := conversations.boss_key_of(manager_session_id):
        return boss
    for handle in handles:
        if boss := _handle_boss_key(conversations, handle):
            return boss
    return None


def _delivered_bosses(
    conversations: Conversations,
    manager_session_id: str | None,
    results: _WaitResults,
) -> set[str]:
    bosses: set[str] = set()
    if boss := conversations.boss_key_of(manager_session_id):
        bosses.add(boss)
    for handle in (*results.invocations, *results.rounds):
        if boss := _handle_boss_key(conversations, handle):
            bosses.add(boss)
    return bosses


@dataclass
class _WaitResults:
    invocation_ids: list[str]
    round_ids: list[str]
    score_ids: list[str]
    invocations: dict[str, InvocationUpdate]
    rounds: dict[str, tuple[Round, str | None]]
    scores: set[str]


_BATCH_WAIT_AGAIN = "Continue this batch with wait(ids=pending_ids, gather=true). "


def _pending_wait_ids(
    conversations: Conversations,
    scores: ScoreManager,
    ids: list[str] | None,
    manager_session_id: str | None,
) -> list[str]:
    if ids is None:
        pending_tasks, pending_rounds = conversations.inbox(manager_session_id)
        try:
            key = conversations.inbox_key(manager_session_id)
        except ValueError:
            key = None
        return [*pending_tasks, *pending_rounds, *scores.inbox(key)]
    delivered = conversations.delivered_tasks | conversations.delivered_rounds
    return [handle for handle in ids if handle not in delivered and not scores.delivered(handle)]


def _score_wait_items(
    scores: ScoreManager, score_ids: list[str], ready_scores: set[str], *, elapsed: bool
) -> list[ScoreTaskPayload]:
    items: list[ScoreTaskPayload] = []
    for handle in score_ids:
        if not elapsed and handle not in ready_scores:
            continue
        finished = scores.is_finished(handle)
        if finished:
            scores.mark_delivered(handle)
        items.append(scores.payload(handle, reason="finished" if finished else "wait_elapsed"))
    return items


def _omitted_note(
    conversations: Conversations,
    updates: list[InvocationPayload],
    rounds: list[RoundPayload],
    score_items: list[ScoreTaskPayload],
) -> str | None:
    """How to read back finished results this include_output=false wait received for good."""
    tasks = [u for u in updates if u["invocation_id"] in conversations.delivered_tasks]
    finished_rounds = [r for r in rounds if r["round_id"] in conversations.delivered_rounds]
    scores = [s for s in score_items if s["reason"] == "finished"]
    if not tasks and not finished_rounds:
        return None
    ways: list[str] = []
    if tasks:
        ways.append(
            "read a task's body with read_conversation(scope='workspace', refs=[message_id])"
        )
    if finished_rounds:
        ways.append(
            "read a meeting round's body with read_conversation(conversation_id=group_id, "
            "since_round=round)"
        )
    if scores:
        ways.append(
            "finished score(s) already include their summary here (re-fetch with "
            "wait(ids=[score_id]) or read results_path)"
        )
    return (
        f"This wait received {len(tasks) + len(finished_rounds)} finished result(s); later inbox "
        "waits will not return them again. include_output=false left out their bodies: "
        + "; ".join(ways)
        + "."
    )


def _wait_payload(
    manager: InvocationManager,
    conversations: Conversations,
    results: _WaitResults,
    ids: list[str] | None,
    include_output: bool,
    wait_seconds: Literal[0, 270, 1500] | None,
    manager_session_id: str | None,
    ctx: Context[Runtime],
    *,
    gather: bool = False,
    attach_next: bool = True,
) -> tuple[WaitPayload, set[str]]:
    scores = _scores(ctx)
    invocation_ids, round_ids, score_ids = (
        results.invocation_ids,
        results.round_ids,
        results.score_ids,
    )
    ready_invocations, ready_rounds, ready_scores = (
        results.invocations,
        results.rounds,
        results.scores,
    )
    elapsed = not ready_invocations and not ready_rounds and not ready_scores
    include_running_output = include_output and wait_seconds == 0
    delivered_reviews: set[str] = set()
    updates: list[InvocationPayload] = []
    for handle in invocation_ids:
        if not elapsed and handle not in ready_invocations:
            continue
        update = ready_invocations.get(handle)
        if isinstance(update, InvocationResult):
            conversations.delivered_tasks.add(handle)
        updates.append(
            update_payload(
                manager,
                conversations,
                handle,
                update,
                include_running_output=include_running_output,
                include_progress=include_output,
            )
        )
    rounds: list[RoundPayload] = []
    round_objects: list[Round] = []
    for handle in round_ids:
        if not elapsed and handle not in ready_rounds:
            continue
        round_, reason = ready_rounds.get(handle) or (conversations.round(handle), None)
        reviews = _review_map(conversations, round_)
        if reason == "seat_lost" and "pending" in reviews.values():
            reason = "review_needed"  # the round reached review after the lost-seat wake
        if round_.finished and not elapsed:
            # One ending just after the window closed is delivered by the next wait as ready.
            conversations.delivered_rounds.add(handle)
        elif not elapsed and reason == "review_needed":
            for run in round_.runs:
                if reviews.get(run.seat_id) == "pending":
                    delivered_reviews.add(review_event_key(handle, run.seat_id, run.attempt))
        round_objects.append(round_)
        rounds.append(
            round_payload(
                round_,
                manager,
                reason or "wait_elapsed",
                include_output=include_output,
                include_running_output=include_running_output and reason != "seat_lost",
                # A round that ended right after seat_lost woke this wait is delivered in full.
                deliver=not elapsed and (round_.finished or reason != "seat_lost"),
                defer_output_return=True,
                reviews=reviews,
                identities=conversations.round_identities(round_),
                entries=conversations.committed_entries(round_.group.id, round_.number),
            )
        )
    if not include_output:
        for update in updates:
            update.pop("output", None)
            update.pop("output_age_ms", None)
            update.pop("progress_heads", None)
            update.pop("progress_age_ms", None)
            update.pop("background_reply", None)
    score_items = _score_wait_items(scores, score_ids, ready_scores, elapsed=elapsed)
    if any(item["reason"] == "finished" for item in score_items):
        elapsed = False
    pending_ids = _pending_wait_ids(conversations, scores, ids, manager_session_id)
    payload: WaitPayload = {
        "reason": "wait_elapsed" if elapsed else "ready",
        "pending_ids": pending_ids,
        "all_finished": not pending_ids,
        "updates": updates,
        "rounds": rounds,
    }
    if score_items:
        payload["scores"] = score_items
    if not include_output and (note := _omitted_note(conversations, updates, rounds, score_items)):
        payload["omitted_note"] = note
    if attach_next:
        _attach_wait_next(
            payload,
            conversations=conversations,
            scores=scores,
            ids=ids,
            manager_session_id=manager_session_id,
            ctx=ctx,
            gather=gather,
            handles=[*invocation_ids, *round_ids, *score_ids],
        )
    mark_round_outputs(payload, round_objects)
    return payload, delivered_reviews


def _attach_wait_next(
    payload: WaitPayload,
    *,
    conversations: Conversations,
    scores: ScoreManager,
    ids: list[str] | None,
    manager_session_id: str | None,
    ctx: Context[Runtime],
    gather: bool,
    handles: list[str] | None = None,
) -> None:
    pending_ids = payload["pending_ids"]
    if pending_ids and gather and ids is not None:
        # A whole-inbox watch would include later waves. Keep the host's direct wait advice.
        guidance = runtime.wait_guidance(
            again=True,
            ctx=ctx,
            session_key=_wait_boss_key(conversations, manager_session_id, pending_ids),
        )
        payload["next"] = _BATCH_WAIT_AGAIN + (
            guidance.replace("omit ids and wait_seconds", "omit wait_seconds").replace(
                "omit ids/wait_seconds", "omit wait_seconds"
            )
        )
    elif pending_ids:
        payload["next"] = runtime.wait_guidance(
            again=True,
            ctx=ctx,
            boss_key=_wait_boss_key(conversations, manager_session_id, pending_ids),
            gather=gather,
        )
    else:
        seen = (
            handles
            if handles is not None
            else [
                *(item["invocation_id"] for item in payload["updates"]),
                *(item["round_id"] for item in payload["rounds"]),
                *(item["score_id"] for item in payload.get("scores", [])),
            ]
        )
        boss_key = _wait_boss_key(conversations, manager_session_id, seen)
        _clear_guidance_if_inbox_idle(ctx, conversations, scores, boss_key, manager_session_id)


def _clear_guidance_if_inbox_idle(
    ctx: Context[Runtime],
    conversations: Conversations,
    scores: ScoreManager,
    boss_key: str | None,
    manager_session_id: str | None = None,
) -> None:
    if boss_key is None:
        return
    if manager_session_id is not None:
        try:
            tasks, rounds = conversations.inbox(manager_session_id)
            inbox_key = conversations.inbox_key(manager_session_id)
        except ValueError:
            return
        if not tasks and not rounds and not scores.inbox(inbox_key):
            runtime.clear_wait_guidance(ctx, boss_key)
        return
    # Explicit-id wait or cancel without manager_session_id: check whether the boss's workspace
    # still has any undelivered inbox items before releasing guidance state.
    owners = conversations._bosses  # pyright: ignore[reportPrivateUsage]
    workspaces = [ws for ws, (key, _host) in owners.items() if key == boss_key]
    if not workspaces:
        runtime.clear_wait_guidance(ctx, boss_key)
        return
    by_invocation = conversations.invocation_workspaces()
    for inv_id, ws in by_invocation.items():
        if ws in workspaces and inv_id not in conversations.delivered_tasks:
            return
    for record in conversations.records.values():
        if record.state.manager_session not in workspaces:
            continue
        for round_id in conversations._rounds:  # pyright: ignore[reportPrivateUsage]
            round_ = conversations._rounds[round_id]  # pyright: ignore[reportPrivateUsage]
            if (
                round_.group.id == record.state.id
                and round_id not in conversations.delivered_rounds
            ):
                return
    for ws in workspaces:
        if scores.inbox(ws):
            return
    runtime.clear_wait_guidance(ctx, boss_key)


async def cancel(
    id: Annotated[  # noqa: A002 - the tool's public argument name
        str,
        Field(
            min_length=1,
            description="An invocation_id from start_agent, a round_id, or a score_id from score.",
        ),
    ],
    manager_session_id: runtime.ManagerSessionId = None,
    *,
    ctx: Context[Runtime],
) -> CancelPayload:
    """Stop a task, round, or scoring job; return its cancelled or already-finished result.
    Running seats become absent, unstarted seats skip, published answers stay and undecided
    answers stay private; scoring jobs keep already-written JSONL lines. CLI side effects are not undone.
    """
    manager = _manager(ctx)
    conversations = _conversations(ctx)
    scores = _scores(ctx)
    state = ctx.request_context.lifespan_context
    boss = _handle_boss_key(conversations, id)
    delivered = False
    state.cancelling.add(id)
    state.refresh_inbox()
    try:
        if scores.known(id):
            payload = await scores.cancel(id)
            delivered = True
            return {"score": payload}
        if _known_invocation(manager, id):
            conversations.collab.revoke_worker_channel(id)
            conversations.collab.queue.cancel_all(id, "cancelled")
            try:
                result = await manager.cancel(id)
            except ValueError as exc:
                raise ToolError(str(exc)) from exc
            await conversations.wait_settled(id)
            conversations.delivered_tasks.add(id)
            delivered = True
            return {"invocation": update_payload(manager, conversations, id, result)}
        try:
            round_ = await conversations.cancel(id)
        except KeyError as exc:
            raise _unknown_handle(id) from exc
        conversations.delivered_rounds.add(id)
        delivered = True
        return {
            "round": round_payload(
                round_,
                conversations.manager,
                "finished",
                reviews=_review_map(conversations, round_),
                identities=conversations.round_identities(round_),
                entries=conversations.committed_entries(round_.group.id, round_.number),
            )
        }
    finally:
        state.cancelling.discard(id)
        if delivered and boss is not None:
            state.mark_inbox_delivered({boss})
            _clear_guidance_if_inbox_idle(ctx, conversations, scores, boss, manager_session_id)
        else:
            state.refresh_inbox()


def _invocation_items(manager: InvocationManager) -> list[InvocationListItem]:
    items: list[InvocationListItem] = []
    for listing in manager.list_invocations():
        item: InvocationListItem = {
            "invocation_id": listing.invocation_id,
            "provider": listing.provider,
            "cwd": str(listing.cwd),
            "status": "running" if listing.status is None else listing.status.value,
            "elapsed_ms": listing.elapsed_ms,
            "events_seen": listing.events_seen,
        }
        if listing.phase is not None:
            item["phase"] = listing.phase.value
        else:
            item["result_read"] = listing.result_read
        if listing.session_id:
            item["session_id"] = listing.session_id
        if listing.error is not None:
            item["error"] = InvocationErrorPayload(
                code=listing.error.code, message=listing.error.message
            )
        items.append(item)
    return items


async def list_invocations(*, ctx: Context[Runtime]) -> InvocationListPayload:
    """Unlisted: the relay asks this before swapping servers; agents use list."""
    from agentnave.bots import BOTS_SCHEMA_VERSION
    from agentnave.update_guard import collect_service_blockers

    conversations = _conversations(ctx)
    manager = _manager(ctx)
    items = _invocation_items(manager)
    safe = (
        manager.restart_safe()
        and conversations.restart_safe()
        and conversations.isolated.restart_safe()
        and ctx.request_context.lifespan_context.retention.restart_safe()
        and ctx.request_context.lifespan_context.wait_tasks.restart_safe()
        and ctx.request_context.lifespan_context.scores.restart_safe()
        and ctx.request_context.lifespan_context.dreams.restart_safe()
        and ctx.request_context.lifespan_context.transport_snapshots.restart_safe()
    )
    return {
        "invocations": items,
        "restart_safe": (
            manager.restart_safe()
            and conversations.restart_safe()
            and conversations.isolated.restart_safe()
            and ctx.request_context.lifespan_context.retention.restart_safe()
            and ctx.request_context.lifespan_context.wait_tasks.restart_safe()
            and ctx.request_context.lifespan_context.scores.restart_safe()
            and ctx.request_context.lifespan_context.dreams.restart_safe()
            and ctx.request_context.lifespan_context.transport_snapshots.restart_safe()
        ),
        "bots_version": BOTS_SCHEMA_VERSION,
        "blockers": cast(
            list[UpdateBlockerPayload],
            collect_service_blockers(
                items=cast(list[dict[str, Any]], items),
                manager=manager,
                conversations=conversations,
                scores=ctx.request_context.lifespan_context.scores,
                dreams=ctx.request_context.lifespan_context.dreams,
                restart_safe=safe,
            ),
        ),
    }


writer_start = _writer_start
task_start_payload = _task_start_payload

__all__ = [
    "_known_round",
    "_known_invocation",
    "_ready_handles",
    "_receive",
    "wait",
    "cancel",
    "_invocation_items",
    "list_invocations",
    "writer_start",
    "task_start_payload",
]
