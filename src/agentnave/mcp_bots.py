"""MCP entrypoints for Bots and Bot memory operations (ADR-0144, ADR-0153)."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult
from pydantic import AfterValidator, Field

from agentnave import provider_health
from agentnave.account_limits import AccountCapacityError
from agentnave.adapters import get_adapter
from agentnave.bot_memory import (
    IMPORT_EXPORT_PROMPT,
    build_import_prompt,
    list_log_facts,
    recall_memories,
    save_profile,
)
from agentnave.bot_projects import list_projects, read_methods, resolve_project
from agentnave.bot_roots import UPGRADE_HINT, BotAssetsBlocked, check_bot_start, verify_bot_home
from agentnave.bot_seats import (
    SpecialistTarget,
    resolve_bot_execution_target,
    specialist_selectable_choices,
    verify_bot_pinned_target,
    verify_bot_seat_access,
)
from agentnave.bots import (
    DEFAULT_PROFILE_LIMIT_BYTES,
    STEWARD_BOT_ID,
    BotConfig,
    ResolvedBotSkill,
    build_bot_context,
    ensure_safe_memory_root,
    general_memory_authorized,
    memory_root,
    read_bots,
    registered_account,
    resolve_bot_identifier,
    resolve_within_dir,
    same_local_path,
    verify_bot_skills,
)
from agentnave.collab.service import worker_cli_command
from agentnave.collab.sidecar import ENV_PYTHON, build_allowed_refs
from agentnave.conversations import Conversations, TaskStart
from agentnave.host import tray_private_client
from agentnave.mcp_gather import point_at_wait, wait_for_handles
from agentnave.mcp_isolated import IsolationInput
from agentnave.mcp_payloads import TaskStartPayload
from agentnave.mcp_reselect import with_reselection
from agentnave.mcp_runtime import (
    ManagerModel,
    ManagerSessionId,
    Runtime,
    _conversations,
    _manager,
    _short_title,
    invocation_request_error,
    meetings_only_refusal,
    task_excluded_providers,
)
from agentnave.mcp_tasks import (
    AUTO_ISOLATION_APPLIED,
    task_start_payload,
    writer_start,
)
from agentnave.members import (
    MemberFileError,
    PermissionFileError,
    ProviderName,
    ProviderOption,
    apply_permission,
    read_members,
    read_permissions,
    validate_provider_options,
)
from agentnave.models import ACCOUNT_ID, InvocationRequest, validate_invocation_inputs
from agentnave.store import BotMemoryMode, BotProjectRecord, Record, TaskRecord
from agentnave.task_isolation import check_resumed_cwd_not_redirected, shares_work_tree
from agentnave.task_start import READ_ONLY_APPLIED, check_session_account
from agentnave.transport.references import ForwardMode, ForwardSpecs

CLEAN_ACCOUNT_APPLIED = "clean account"


def _title_from_prompt(prompt: str) -> str:
    first = next((line.strip() for line in prompt.splitlines() if line.strip()), "")
    return first[:30]


def _resolve_registered_bot(bot_id: str, root: Path) -> BotConfig:
    try:
        document = read_bots(root)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if document is None or not document.bots:
        raise ToolError("No bots are configured in bots.json. Create a bot in the AgentNave App.")
    bot = next((item for item in document.bots if item.id == bot_id), None)
    if bot is None:
        known = ", ".join(item.id for item in document.bots)
        raise ToolError(f"Unknown bot {bot_id!r}. Configured bots: {known}.")
    return bot


def _resolve_specialist(identifier: str, root: Path) -> BotConfig:
    try:
        return resolve_bot_identifier(identifier, root=root)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


def _bot_provider_options(target: SpecialistTarget) -> tuple[dict[str, ProviderOption], list[str]]:
    options: dict[str, ProviderOption] = {"model": target.model}
    if target.effort is not None and target.effort.strip():
        options["effort"] = target.effort.strip()
    applied: list[str] = [CLEAN_ACCOUNT_APPLIED] if target.account_kind == "clean" else []
    try:
        if (members := read_members()) is not None:
            members.add_model_options("task", target.provider, target.model, options, applied)
        apply_permission(read_permissions(), target.provider, {}, options, applied)
    except (MemberFileError, PermissionFileError) as exc:
        raise ToolError(str(exc)) from exc
    return options, applied


def _resolve_resumed_target(
    conversations: Conversations,
    bot: BotConfig,
    session_id: str,
    manager_session_id: str | None,
    *,
    access: Literal["read", "write"] | None = None,
) -> SpecialistTarget | None:
    resumed = conversations.resume_task(session_id, None, manager_session_id)
    if resumed is None or resumed.bot != bot.id:
        return None
    if resumed.seat is not None and resumed.seat.strip():
        verify_bot_seat_access(resumed.seat, host=conversations.host, access=access)
    model = resumed.model or (bot.model if bot.provider == resumed.provider and bot.model else "")
    if not model:
        return None
    account = registered_account(resumed.provider, resumed.account, root=conversations.root)
    return SpecialistTarget(
        provider=cast(ProviderName, resumed.provider),
        account=resumed.account,
        model=model,
        effort=(resumed.effort or "").strip() or None,
        seat=resumed.seat,
        seat_fallback=None,
        account_kind=account.kind if account is not None else None,
    )


def _resolve_execution_target(
    conversations: Conversations,
    bot: BotConfig,
    *,
    seat: str | None,
    session_id: str | None,
    manager_session_id: str | None,
    access: Literal["read", "write"] | None = None,
    tray_import: bool = False,
    provider: ProviderName | None = None,
    account: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    allow_seat_fallback: bool = False,
) -> SpecialistTarget:
    pinned = any(item is not None for item in (provider, account, model, effort))
    try:
        if pinned:
            if session_id is not None:
                raise ValueError(
                    "provider/account/model/effort cannot be combined with session_id; "
                    "omit candidate overrides when resuming an existing specialist session."
                )
            return verify_bot_pinned_target(
                bot,
                seat=seat,
                provider=provider,
                account=account,
                model=model,
                effort=effort,
                host=conversations.host,
                excluded=task_excluded_providers(),
                root=conversations.root,
                access=access,
                allow_seat_fallback=allow_seat_fallback,
            )
        if (
            seat is None
            and session_id is not None
            and (
                resumed_target := _resolve_resumed_target(
                    conversations, bot, session_id, manager_session_id, access=access
                )
            )
            is not None
        ):
            return resumed_target
        return resolve_bot_execution_target(
            bot,
            seat=seat,
            host=conversations.host,
            excluded=task_excluded_providers(),
            root=conversations.root,
            access=access,
            tray_import=tray_import,
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


def _session_belongs_to_show(records: list[Record], session_id: str, provider: str) -> bool:
    for record in records:
        state = record.state
        if state.kind != "show":
            continue
        by_seat = {seat.id: seat for seat in state.seats}
        for seat_id, saved in state.sessions.items():
            seat = by_seat.get(seat_id)
            if saved.session_id == session_id and (seat is None or seat.provider == provider):
                return True
        for saved_round in state.rounds:
            for seat_run in saved_round.seats:
                seat = by_seat.get(seat_run.seat_id)
                if seat_run.session_id == session_id and (
                    seat is None or seat.provider == provider
                ):
                    return True
    return False


def _resolve_bot_resume(
    conversations: Conversations,
    bot: BotConfig,
    target: SpecialistTarget,
    session_id: str | None,
    cwd: str | None,
    manager_session_id: str | None,
    *,
    include_general: bool,
) -> tuple[str, TaskRecord | None]:
    resumed: TaskRecord | None = None
    if session_id is not None:
        recorded = conversations.session_records(session_id)
        if _session_belongs_to_show(recorded, session_id, target.provider):
            raise ValueError(
                f"session_id {session_id!r} belongs to a meeting or bot room and cannot be resumed "
                f"via start_bot; omit session_id to start a separate thread for bot {bot.id!r}"
            )
        resumed = conversations.resume_task(session_id, target.provider, manager_session_id)
        if resumed is None:
            prior_tasks = [
                task
                for record in recorded
                if record.state.kind == "task"
                for task in record.state.tasks
                if task.session_id == session_id
            ]
            if prior_tasks:
                other = next(
                    (task.provider for task in prior_tasks if task.provider != target.provider),
                    None,
                )
                if other is not None:
                    raise ValueError(
                        f"session_id {session_id!r} belongs to provider {other!r}, not "
                        f"{target.provider!r}; omit session_id to start a new thread for bot "
                        f"{bot.id!r}"
                    )
                raise ValueError(
                    f"session_id {session_id!r} belongs to another workspace and cannot be "
                    f"resumed here; omit session_id to start a new thread for bot {bot.id!r}"
                )
            raise ValueError(
                f"session_id {session_id!r} has no verifiable ownership for bot {bot.id!r} on "
                f"{target.provider!r}; omit session_id to start a new thread for this bot"
            )
        if resumed.bot != bot.id:
            owner = f"bot {resumed.bot!r}" if resumed.bot else "a non-bot task"
            raise ValueError(
                f"session_id belongs to {owner}, not bot {bot.id!r}; omit session_id to start "
                "a separate thread for this bot"
            )
        check_session_account(recorded, session_id, target.provider, target.account)
        if (
            cwd is not None
            and not same_local_path(cwd, resumed.cwd)
            and (resumed.isolation_path is None or not same_local_path(cwd, resumed.isolation_path))
        ):
            raise ValueError(
                f"session_id {session_id!r} belongs to cwd {resumed.cwd!r}, not {cwd!r}; "
                f"omit session_id to start a new thread for bot {bot.id!r}"
            )
        if not include_general:
            same_session_tasks = [
                task
                for record in recorded
                if record.state.kind == "task"
                for task in record.state.tasks
                if task.session_id == session_id and task.provider == target.provider
            ]
            if any(task.bot_general_memory is not False for task in same_session_tasks):
                raise ValueError(
                    f"session_id {session_id!r} may contain general memory that is no longer "
                    f"authorized for this host; omit session_id to start a new thread for bot "
                    f"{bot.id!r}"
                )
        cwd = cwd or resumed.cwd
    if cwd is None:
        raise ValueError("cwd is required for a new bot task; pass an absolute existing directory")
    return cwd, resumed


async def _bot_project_scope(
    bot: BotConfig,
    cwd: str,
    resumed: TaskRecord | None,
    bot_memory_mode: BotMemoryMode,
    data_root: Path | None = None,
) -> BotProjectRecord | None:
    """Gate the start (no root switch in progress, a safe v3 root) and return the verifiable
    project a v3 specialist run is bound to, from the Git common directory of cwd (every
    worktree of one repository shares it); None outside a repository, for an import, and for
    legacy v1/v2 entries. A resumed session keeps its layout and project (ADR-0153)."""
    if data_root is not None:
        try:
            check_bot_start(bot, data_root, action="启动或续接专业员工")
        except BotAssetsBlocked as exc:
            raise ToolError(str(exc)) from exc
    project: BotProjectRecord | None = None
    if bot.scoped_memory and bot_memory_mode != "import":
        if resumed is not None and not Path(cwd).is_dir():
            # A resumed isolated directory that is rebuilt later keeps its recorded project.
            project = resumed.bot_project
        elif (scope := await asyncio.to_thread(resolve_project, cwd)) is not None:
            project = BotProjectRecord(key=scope.key, identity=scope.identity, root=scope.root)
    if resumed is not None:
        layout = 3 if bot.scoped_memory else None
        if resumed.bot_memory_layout != layout:
            raise ValueError(
                f"session_id belongs to a run of bot {bot.id!r} started under another bots.json "
                "memory layout; omit session_id to start a new thread for this specialist"
            )
        before = resumed.bot_project.key if resumed.bot_project is not None else None
        if before != (project.key if project is not None else None):
            raise ValueError(
                f"session_id belongs to another project of bot {bot.id!r}; omit session_id to "
                "start a new thread in this project"
            )
    return project


async def _needs_auto_isolation(
    conversations: Conversations,
    cwd: str,
    access: Literal["read", "write"],
    session_id: str | None,
    manager_session_id: str | None,
    earlier_writers: list[Path] | None = None,
) -> bool:
    if access != "write" or session_id is not None:
        return False
    others = [
        *(earlier_writers or ()),
        *conversations.running_writer_cwds(manager_session_id),
    ]
    if not others:
        return False
    return await asyncio.to_thread(shares_work_tree, Path(cwd), others)


async def _acquire_and_start_bot_task(
    conversations: Conversations,
    bot: BotConfig,
    target: SpecialistTarget,
    *,
    prompt: str,
    cwd: str,
    title: str | None,
    session_id: str | None,
    resumed: TaskRecord | None,
    access: Literal["read", "write"],
    options: dict[str, ProviderOption],
    isolation: IsolationInput | None,
    isolation_auto: bool,
    manager_model: str | None,
    manager_session_id: str | None,
    include_general: bool,
    resolved_skills: list[ResolvedBotSkill],
    bot_memory_mode: BotMemoryMode = "auto",
    keep_warm: bool = True,
    boss_bot: bool = False,
    forward: ForwardSpecs | None = None,
    forward_mode: ForwardMode = "auto",
    board_keys: list[str] | None = None,
    authorized_refs: list[str] | None = None,
) -> tuple[InvocationRequest, TaskStart]:
    manager_workspace = (
        conversations.new_manager_session(manager_session_id) if session_id is None else None
    )
    check_resumed_cwd_not_redirected(Path(cwd), resumed)
    bot_project = await _bot_project_scope(bot, cwd, resumed, bot_memory_mode, conversations.root)
    resumed_acquired = None
    hold = None
    if not Path(cwd).is_dir() and resumed is not None:
        validate_invocation_inputs(
            target.provider, prompt, Path(cwd), session_id, require_cwd_dir=False
        )
        resumed_acquired = await conversations.acquire_resumed_isolation(
            Path(cwd), resumed, manager_session_id
        )
    reserved_id: str | None = None
    isolation_requested = isolation is not None or isolation_auto
    isolation_ref = isolation.ref if isolation is not None else None
    try:
        base_request = InvocationRequest(
            provider=target.provider,
            prompt=prompt,
            cwd=Path(cwd),
            session_id=session_id,
            provider_options=options,
            read_only=access == "read",
            account=target.account,
        )
        validate_provider_options(base_request)
        if resumed_acquired is not None:
            assert resumed is not None
            hold = conversations.bind_resumed_isolation(base_request, resumed_acquired, resumed)
            resumed_acquired = None
        else:
            try:
                hold = await conversations.acquire_task_isolation(
                    base_request,
                    manager_session_id,
                    isolation_requested=isolation_requested,
                    isolation_ref=isolation_ref,
                    resumed_task=resumed,
                    manager_workspace=manager_workspace,
                )
            except AccountCapacityError:
                raise
            except (ValueError, OSError) as exc:
                if not isolation_auto:
                    raise
                raise ToolError(
                    "automatic isolation failed (another write task of this boss works in this "
                    f"checkout): {exc}"
                ) from exc
        isolated_root = Path(hold.info.path) if hold.info is not None else None
        reserved_id = str(uuid.uuid4())
        ws_id = (
            (conversations.task_workspace(resumed) if resumed is not None else None)
            or manager_workspace
            or conversations.new_manager_session(manager_session_id)
            or ""
        )
        memory_dirs = conversations.bot_memory_dirs(
            bot,
            include_general=include_general,
            project=bot_project.key if bot_project is not None else None,
        )
        allowed_refs = (
            build_allowed_refs(authorized_refs or (), forward or ())
            if (authorized_refs or forward)
            else None
        )
        worker_env = await conversations.collab.register_worker_channel(
            invocation_id=reserved_id,
            workspace_id=ws_id,
            conversation_id="",
            allowed_refs=allowed_refs,
            isolated_root=isolated_root,
            bot_memory=memory_dirs,
            resume_session=(target.provider, session_id) if session_id else None,
        )
        legacy_persona = (
            get_adapter(bot.provider).persona_filename if bot.provider is not None else None
        )
        bot_context = build_bot_context(
            bot,
            persona_filename=legacy_persona,
            general_memory_root=(memory_root(conversations.root) if include_general else None),
            worker_command=worker_cli_command(worker_env.get(ENV_PYTHON)),
            resolved_skills=resolved_skills,
            project=bot_project.key if bot_project is not None else None,
            importing=bot_memory_mode == "import",
        )
        request = replace(base_request, bot_context=bot_context)
        hold = replace(hold, request=replace(hold.request, bot_context=bot_context))
        started = conversations.start_task(
            request,
            title if title is not None else _title_from_prompt(prompt),
            None,
            manager_model=manager_model,
            manager_session_id=manager_session_id,
            role=bot.name or bot.id,
            seat=target.seat,
            forward=forward,
            forward_mode=forward_mode,
            access=access,
            isolation_requested=isolation_requested,
            isolation_ref=isolation_ref,
            hold=hold,
            manager_workspace=manager_workspace,
            board_keys=board_keys,
            reserved_id=reserved_id,
            worker_channel_env=worker_env,
            bot=bot.id,
            bot_dir=str(bot.local_dir()),
            bot_memory_mode=bot_memory_mode,
            bot_general_memory=include_general,
            bot_memory_layout=3 if bot.scoped_memory else None,
            bot_project=bot_project,
            keep_warm=keep_warm,
        )
        actual_ws = conversations.records[started.conversation_id].state.manager_session
        conversations.collab.sidecar.bind_conversation(
            started.invocation_id, started.conversation_id, workspace_id=actual_ws
        )
        if boss_bot:
            conversations.collab.register_boss_bot_invocation(started.invocation_id)
    except BaseException:
        if reserved_id is not None:
            conversations.collab.revoke_worker_channel(reserved_id)
        if hold is not None:
            await conversations.give_back_isolation(hold)
        elif resumed_acquired is not None:
            await conversations.give_back_resumed(resumed_acquired)
        raise
    return request, started


async def _launch_bot_task(
    ctx: Context[Runtime],
    bot: BotConfig,
    target: SpecialistTarget,
    *,
    prompt: str,
    cwd: str | None,
    title: str | None,
    session_id: str | None,
    access: Literal["read", "write"],
    manager_session_id: str | None,
    manager_model: str | None,
    include_general: bool,
    bot_memory_mode: BotMemoryMode = "auto",
    keep_warm: bool = True,
    boss_bot: bool = False,
    isolation: IsolationInput | None = None,
    earlier_writers: list[Path] | None = None,
    forward: ForwardSpecs | None = None,
    forward_mode: ForwardMode = "auto",
    board_keys: list[str] | None = None,
    authorized_refs: list[str] | None = None,
    propagate_capacity_error: bool = False,
) -> TaskStartPayload:
    conversations = _conversations(ctx)
    manager = _manager(ctx)
    options, applied = _bot_provider_options(target)
    if access == "read":
        applied.append(READ_ONLY_APPLIED)
    try:
        resolved_skills = verify_bot_skills(bot) if bot_memory_mode != "import" else []
        resolved_cwd, resumed = _resolve_bot_resume(
            conversations,
            bot,
            target,
            session_id,
            cwd,
            manager_session_id,
            include_general=include_general,
        )
        provider_health.check(
            conversations.root,
            [(target.provider, target.account, target.model)],
            resume=session_id is not None,
        )
        async with writer_start(ctx, manager_session_id, access):
            isolation_auto = (
                False
                if isolation is not None
                else await _needs_auto_isolation(
                    conversations,
                    resolved_cwd,
                    access,
                    session_id,
                    manager_session_id,
                    earlier_writers,
                )
            )
            request, started = await _acquire_and_start_bot_task(
                conversations,
                bot,
                target,
                prompt=prompt,
                cwd=resolved_cwd,
                title=title,
                session_id=session_id,
                resumed=resumed,
                access=access,
                options=options,
                isolation=isolation,
                isolation_auto=isolation_auto,
                manager_model=manager_model,
                manager_session_id=manager_session_id,
                include_general=include_general,
                resolved_skills=resolved_skills,
                bot_memory_mode=bot_memory_mode,
                keep_warm=keep_warm,
                boss_bot=boss_bot,
                forward=forward,
                forward_mode=forward_mode,
                board_keys=board_keys,
                authorized_refs=authorized_refs,
            )
            if (
                earlier_writers is not None
                and access == "write"
                and isolation is None
                and not isolation_auto
                and session_id is None
            ):
                earlier_writers.append(Path(resolved_cwd))
    except ToolError:
        raise
    except AccountCapacityError as exc:
        if propagate_capacity_error:
            raise
        raise ToolError(str(exc)) from exc
    except ValueError as exc:
        raise invocation_request_error(target.provider, exc) from exc
    except OSError as exc:
        raise ToolError(
            f"Unable to prepare or save the bot task: {exc}. Check permissions and free disk "
            "space for the cwd and the AgentNave data directory, then retry."
        ) from exc
    if isolation_auto:
        applied.append(AUTO_ISOLATION_APPLIED)
    payload = await task_start_payload(ctx, manager, request, started, access, applied)
    payload["bot"] = bot.id
    if target.account_kind is not None:
        payload["account_kind"] = target.account_kind
    if target.seat is not None:
        payload["seat"] = target.seat
    if target.seat_fallback is not None:
        payload["seat_fallback"] = target.seat_fallback
    return payload


async def _launch_bot_with_reselection(
    ctx: Context[Runtime],
    bot: BotConfig,
    *,
    seat: str | None,
    prompt: str,
    cwd: str | None,
    title: str | None,
    session_id: str | None,
    access: Literal["read", "write"],
    manager_session_id: str | None,
    manager_model: str | None,
    include_general: bool,
    provider: ProviderName | None = None,
    account: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    allow_seat_fallback: bool = False,
    tray_import: bool = False,
    bot_memory_mode: BotMemoryMode = "auto",
    keep_warm: bool = True,
    boss_bot: bool = False,
    isolation: IsolationInput | None = None,
    earlier_writers: list[Path] | None = None,
    forward: ForwardSpecs | None = None,
    forward_mode: ForwardMode = "auto",
    board_keys: list[str] | None = None,
    authorized_refs: list[str] | None = None,
) -> TaskStartPayload:
    """Resolve and launch a specialist, reselecting on the same seat only if a slot races full."""
    conversations = _conversations(ctx)
    pinned = any(item is not None for item in (provider, account, model, effort))
    can_fallback = (
        (allow_seat_fallback and bool(seat))
        if pinned
        else (session_id is None and bool(seat) and not tray_import)
    )
    choices = specialist_selectable_choices(
        seat, conversations.host, allow_fallback=can_fallback, access=access
    )

    async def _launch_once() -> TaskStartPayload:
        target = _resolve_execution_target(
            conversations,
            bot,
            seat=seat,
            session_id=session_id,
            manager_session_id=manager_session_id,
            access=access,
            tray_import=tray_import,
            provider=provider,
            account=account,
            model=model,
            effort=effort,
            allow_seat_fallback=allow_seat_fallback and bool(seat),
        )
        return await _launch_bot_task(
            ctx,
            bot,
            target,
            prompt=prompt,
            cwd=cwd,
            title=title,
            session_id=session_id,
            access=access,
            manager_session_id=manager_session_id,
            manager_model=manager_model,
            include_general=include_general,
            bot_memory_mode=bot_memory_mode,
            keep_warm=keep_warm,
            boss_bot=boss_bot,
            isolation=isolation,
            earlier_writers=earlier_writers,
            forward=forward,
            forward_mode=forward_mode,
            board_keys=board_keys,
            authorized_refs=authorized_refs,
            propagate_capacity_error=True,
        )

    return await with_reselection(_launch_once, choices)


async def start_bot(
    bot: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Configured specialist stable id or unique display name from bots.json "
                "(duplicate display names require the stable id)."
            ),
        ),
    ],
    prompt: Annotated[
        str, Field(min_length=1, description="Self-contained task brief for this bot.")
    ],
    cwd: Annotated[
        str | None, Field(min_length=1, description="Absolute working directory.")
    ] = None,
    seat: Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=128,
            description=(
                "Optional configured seat id from list_members to run this specialist as that "
                "seat's CLI, account and model. Omit to keep a legacy bound bot's saved choice; "
                "required for unbound v2 specialists on a new thread."
            ),
        ),
    ] = None,
    provider: Annotated[
        ProviderName | None,
        Field(
            description=(
                "Optional recommended CLI provider to re-verify verbatim (must match current seat "
                "or legacy binding; never grants extra permission)."
            )
        ),
    ] = None,
    account: Annotated[
        str | None,
        Field(
            pattern=ACCOUNT_ID,
            description=(
                "Optional recommended account id to re-verify verbatim alongside provider and "
                "model; omit it when the recommendation names none (the default account)."
            ),
        ),
    ] = None,
    model: Annotated[
        str | None,
        Field(
            min_length=1,
            description="Optional recommended model to re-verify verbatim alongside provider and account.",
        ),
    ] = None,
    effort: Annotated[
        str | None,
        Field(
            min_length=1,
            description="Optional recommended effort tier to re-verify verbatim.",
        ),
    ] = None,
    title: Annotated[str | None, AfterValidator(_short_title)] = None,
    session_id: Annotated[
        str | None,
        Field(min_length=1, description="Resume an earlier native session of this same bot."),
    ] = None,
    forward: Annotated[
        ForwardSpecs | None,
        Field(
            description=(
                "Pass wait message_id for successful tasks or committed meeting entries from "
                "your workspace or a claimed source as data. Can combine with session_id."
            )
        ),
    ] = None,
    forward_mode: Annotated[
        ForwardMode,
        Field(
            description="auto attaches oversized results; inline keeps text in prompt; attach uses files."
        ),
    ] = "auto",
    access: Annotated[
        Literal["read", "write"],
        Field(description="read (default) or write (auto-isolated on concurrent writes)."),
    ] = "read",
    wait: bool = False,
    manager_session_id: ManagerSessionId = None,
    manager_model: ManagerModel = None,
    *,
    ctx: Context[Runtime],
) -> Annotated[CallToolResult, dict[str, Any]]:
    """Start or resume a configured specialist/Bot with its persona, skills, and own memory. Pass
    the specialist's stable id or unique display name, a self-contained prompt, and an absolute
    cwd (omit cwd only when resuming this specialist's session_id). Pass seat to run as an
    existing local AGN seat's CLI, account and model (required when the specialist has no legacy
    binding); optional provider/account/model/effort re-verify a recommend_seat choice verbatim
    without re-rolling. Set access='write' for file edits
    (concurrent writes auto-isolate). Use forward to pass task or
    meeting results as data. Receive results, cancel, or
    answer native prompts with wait, cancel, and answer_prompt."""
    from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

    conversations = _conversations(ctx)
    try:
        ensure_new_work_allowed(conversations.root, action="启动或续接 Bot")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    if (refusal := meetings_only_refusal("start_bot")) is not None:
        raise ToolError(refusal)
    config = _resolve_specialist(bot, conversations.root)
    include_general = general_memory_authorized(conversations.host, conversations.root)
    payload = await _launch_bot_with_reselection(
        ctx,
        config,
        seat=seat,
        prompt=prompt,
        cwd=cwd,
        title=title,
        session_id=session_id,
        access=access,
        manager_session_id=manager_session_id,
        manager_model=manager_model,
        include_general=include_general,
        provider=provider,
        account=account,
        model=model,
        effort=effort,
        boss_bot=True,
        forward=forward,
        forward_mode=forward_mode,
    )
    if handle := payload.get("invocation_id"):
        if wait:
            await wait_for_handles(
                ctx, payload, [handle], manager_session_id, tool_name="start_bot"
            )
        else:
            point_at_wait(ctx, payload, manager_session_id)
    return CallToolResult(content=[], structured_content=dict(payload))


def _memory_bot(bot_id: str | None, root: Path) -> BotConfig:
    if not bot_id:
        raise ToolError("bot is required for memory actions.")
    return _resolve_registered_bot(bot_id, root)


def _memory_overview(config: BotConfig, data_root: Path) -> dict[str, Any]:
    target_dir = config.local_dir()
    try:
        verify_bot_home(config, data_root)
        ensure_safe_memory_root(target_dir)
        profile_path = resolve_within_dir(target_dir, "PROFILE.md")
        profile_raw = profile_path.read_bytes() if profile_path.is_file() else b""
        return {
            "bot": config.id,
            "dir": str(target_dir),
            "profile": profile_raw.decode("utf-8", "ignore"),
            "profile_sha": hashlib.sha256(profile_raw).hexdigest(),
            "profile_limit_bytes": config.profile_limit_bytes or DEFAULT_PROFILE_LIMIT_BYTES,
            "facts": list_log_facts(target_dir),
            "export_prompt": IMPORT_EXPORT_PROMPT,
            "bots_version": config.bots_version,
            **(
                {
                    "methods_sha": methods[0],
                    "methods": methods[1],
                    "projects": list_projects(config),
                }
                if config.scoped_memory and (methods := read_methods(config))
                else {}
            ),
        }
    except (OSError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


async def bot_memory_action(
    action: Literal[
        "overview",
        "recall",
        "save_profile",
        "start_import",
        "dream_plan",
        "dream_run",
        "dream_adopt",
        "dream_dismiss",
        "dream_undo",
    ],
    bot: str | None = None,
    seat: Annotated[str | None, Field(min_length=1, max_length=128)] = None,
    provider: Annotated[str | None, Field(min_length=1, max_length=64)] = None,
    account: Annotated[str | None, Field(min_length=1, max_length=64)] = None,
    model: Annotated[str | None, Field(min_length=1, max_length=128)] = None,
    effort: Annotated[str | None, Field(min_length=1, max_length=64)] = None,
    query: str | None = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    raw_text: str | None = None,
    new_profile: str | None = None,
    expected_profile_sha: str | None = None,
    wait: bool = False,
    day: Annotated[str | None, Field(min_length=1, max_length=32)] = None,
    scope: Annotated[str | None, Field(min_length=1, max_length=256)] = None,
    prefilter: bool = False,
    idle_minutes: Annotated[int, Field(ge=0, le=1440)] = 0,
    lookback_days: Annotated[int, Field(ge=0, le=1)] = 0,
    repo_lessons: bool = False,
    run_id: Annotated[str | None, Field(min_length=1, max_length=160)] = None,
    proposal_index: Annotated[int | None, Field(ge=0, le=10000)] = None,
    applied_index: Annotated[int | None, Field(ge=0, le=10000)] = None,
    manager_session_id: ManagerSessionId = None,
    *,
    ctx: Context[Runtime],
) -> dict[str, Any]:
    """Internal hidden tool for Bot memory and tray-private dreaming operations."""
    if action in ("dream_plan", "dream_run"):
        from agentnave.dream import handle_dream_action

        return await handle_dream_action(
            ctx,
            action=action,
            day=day,
            bot=bot,
            scope=scope,
            seat=seat,
            provider=provider,
            account=account,
            model=model,
            effort=effort,
            prefilter=prefilter,
            idle_minutes=idle_minutes,
            lookback_days=lookback_days,
            repo_lessons=repo_lessons,
            manager_session_id=manager_session_id,
        )
    if action == "dream_adopt":
        from agentnave.dream import handle_dream_adopt

        return await handle_dream_adopt(ctx, run_id=run_id, proposal_index=proposal_index)
    if action == "dream_dismiss":
        from agentnave.dream import handle_dream_dismiss

        return await handle_dream_dismiss(ctx, run_id=run_id, proposal_index=proposal_index)
    if action == "dream_undo":
        from agentnave.dream import handle_dream_undo

        return await handle_dream_undo(
            ctx, run_id=run_id, applied_index=applied_index, proposal_index=proposal_index
        )
    conversations = _conversations(ctx)
    root = conversations.root
    config = _memory_bot(bot, root)
    if action == "overview":
        return _memory_overview(config, root)
    if action == "recall":
        if not query or not query.strip():
            raise ToolError("recall requires a non-empty query.")
        try:
            # Resolved like the worker channel's recall, so a root reached through a system
            # link such as /tmp still matches the files found under it.
            mem_scope = conversations.bot_memory_dirs(config, include_general=True)
            verify_bot_home(config, root)
            matches = recall_memories(
                mem_scope.private.resolve(),
                mem_scope.general.resolve() if mem_scope.general is not None else None,
                query,
                limit=limit,
                scoped=mem_scope.scoped,
            )
        except (OSError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return {"matches": matches}
    if action == "save_profile":
        from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

        try:
            ensure_new_work_allowed(root, action="保存 Bot 档案")
        except UpdateGuardError as exc:
            raise ToolError(str(exc)) from exc
        if config.id == STEWARD_BOT_ID:
            raise ToolError(
                "Steward bot is retired and retained read-only; PROFILE.md cannot be modified for steward."
            )
        if new_profile is None or expected_profile_sha is None:
            raise ToolError("save_profile requires new_profile and expected_profile_sha.")
        try:
            sha = save_profile(
                config,
                new_profile,
                expected_profile_sha=expected_profile_sha,
                by="app",
                data_root=root,
            )
        except (OSError, TimeoutError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return {"profile_sha": sha}
    if action != "start_import":
        raise ToolError(f"Unsupported action: {action}")
    from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

    try:
        ensure_new_work_allowed(root, action="发起 Bot 记忆导入")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    if config.id == STEWARD_BOT_ID:
        raise ToolError(
            "Steward bot is retired and retained read-only; memory import cannot run for steward."
        )
    if not config.scoped_memory:
        raise ToolError(
            f"bots.json 仍为 v{config.bots_version}，导入的员工经验无法写入。{UPGRADE_HINT}"
        )
    bot_dir = config.local_dir()
    if not bot_dir.is_dir():
        raise ToolError(f"Bot directory does not exist: {bot_dir}")
    if raw_text is None or not raw_text.strip():
        raise ToolError("start_import requires non-empty raw_text.")
    target = _resolve_execution_target(
        conversations,
        config,
        seat=seat,
        session_id=None,
        manager_session_id=manager_session_id,
        tray_import=tray_private_client(),
    )
    try:
        task_prompt = build_import_prompt(raw_text, target_label=config.name or config.id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    payload = await _launch_bot_task(
        ctx,
        config,
        target,
        prompt=task_prompt,
        cwd=str(bot_dir),
        title=f"导入记忆 · {config.name or config.id}",
        session_id=None,
        access="read",
        manager_session_id=manager_session_id,
        manager_model=None,
        include_general=False,
        bot_memory_mode="import",
        keep_warm=False,
    )
    if handle := payload.get("invocation_id"):
        if wait:
            await wait_for_handles(
                ctx, payload, [handle], manager_session_id, tool_name="bot_memory_action"
            )
        else:
            point_at_wait(ctx, payload, manager_session_id)
    return dict(payload)
