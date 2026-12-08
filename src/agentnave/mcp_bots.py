"""MCP entrypoints for Bots, on-demand Bot rooms, and Bot memory operations (ADR-0144)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import anyio
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult
from pydantic import AfterValidator, Field

from agentnave import accounts, provider_health
from agentnave import mcp_runtime as runtime
from agentnave.account_limits import AccountCapacityError
from agentnave.bot_delegation import Hooks
from agentnave.bot_memory import (
    IMPORT_EXPORT_PROMPT,
    apply_dream_result,
    build_import_prompt,
    check_dream_needed,
    list_log_facts,
    list_pending,
    prepare_dream,
    promote_facts_to_shared,
    recall_memories,
    resolve_pending,
)
from agentnave.bots import (
    DEFAULT_PROFILE_LIMIT_BYTES,
    SHARED_DIR_NAME,
    STEWARD_BOT_ID,
    BotConfig,
    BotRoomConfig,
    default_shared_dir,
    ensure_safe_memory_root,
    read_bot_rooms,
    read_bots,
    resolve_within_dir,
    same_local_path,
    verify_bot_account,
)
from agentnave.conversations import Conversations, TaskStart
from agentnave.group import GroupSeat
from agentnave.mcp_gather import deliver_gathered, gather_wait, until_gathered
from agentnave.mcp_payloads import GroupSeatPayload, ShowRunPayload, TaskStartPayload
from agentnave.mcp_runtime import (
    ManagerModel,
    ManagerSessionId,
    Runtime,
    _conversations,
    _manager,
    _short_title,
    _unreceived,
    invocation_request_error,
    round_payload,
)
from agentnave.mcp_tasks import (
    AUTO_ISOLATION_APPLIED,
    task_start_payload,
    waited_dispatch,
    writer_start,
)
from agentnave.mcp_wait_tasks import WaitArguments, start_wait_task, wait_task_request
from agentnave.members import (
    PermissionFileError,
    ProviderOption,
    apply_permission,
    read_permissions,
    validate_provider_options,
)
from agentnave.models import InvocationRequest, validate_invocation_inputs
from agentnave.store import BOT_ROOM_HOST, TaskLineage, TaskRecord
from agentnave.task_isolation import check_resumed_cwd_not_redirected, shares_work_tree
from agentnave.task_start import READ_ONLY_APPLIED, check_session_account

CLEAN_ACCOUNT_APPLIED = "clean account"
type BotMemoryMode = Literal["auto", "shared_pending_only", "private_pending_only", "disabled"]


def _title_from_prompt(prompt: str) -> str:
    first = next((line.strip() for line in prompt.splitlines() if line.strip()), "")
    return first[:30]


def _require_steward_enabled(bot_id: str, root: Path) -> None:
    """A turned-off Steward keeps its data but never runs (ADR-0147)."""
    if bot_id != STEWARD_BOT_ID:
        return
    try:
        document = read_bots(root)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if document is not None and not document.steward_enabled:
        raise ToolError("Steward is disabled in bots.json. Enable Steward in Settings -> Bot.")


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
    try:
        verify_bot_account(bot, root)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return bot


def _bot_provider_options(bot: BotConfig) -> tuple[dict[str, ProviderOption], list[str]]:
    options: dict[str, ProviderOption] = {"model": bot.model}
    if bot.effort is not None:
        options["effort"] = bot.effort
    applied: list[str] = [CLEAN_ACCOUNT_APPLIED]
    try:
        apply_permission(read_permissions(), bot.provider, {}, options, applied)
    except PermissionFileError as exc:
        raise ToolError(str(exc)) from exc
    return options, applied


def _session_belongs_to_show(conversations: Conversations, session_id: str, provider: str) -> bool:
    for record in conversations.records.values():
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
    session_id: str | None,
    cwd: str | None,
    manager_session_id: str | None,
) -> tuple[str, TaskRecord | None]:
    resumed: TaskRecord | None = None
    if session_id is not None:
        resumed = conversations.resume_task(session_id, bot.provider, manager_session_id)
        if _session_belongs_to_show(conversations, session_id, bot.provider):
            raise ValueError(
                f"session_id {session_id!r} belongs to a meeting or bot room and cannot be resumed "
                f"via start_bot; omit session_id to start a separate thread for bot {bot.id!r}"
            )
        if resumed is not None:
            if resumed.bot != bot.id:
                owner = f"bot {resumed.bot!r}" if resumed.bot else "a non-bot task"
                raise ValueError(
                    f"session_id belongs to {owner}, not bot {bot.id!r}; omit session_id to start "
                    "a separate thread for this bot"
                )
            cwd = cwd or resumed.cwd
        check_session_account(conversations.records.values(), session_id, bot.provider, bot.account)
    if cwd is None:
        raise ValueError("cwd is required for a new bot task; pass an absolute existing directory")
    return cwd, resumed


async def _needs_auto_isolation(
    conversations: Conversations,
    cwd: str,
    access: Literal["read", "write"],
    session_id: str | None,
    manager_session_id: str | None,
) -> bool:
    if access != "write" or session_id is not None:
        return False
    others = conversations.running_writer_cwds(manager_session_id)
    if not others:
        return False
    return await asyncio.to_thread(shares_work_tree, Path(cwd), others)


async def _acquire_and_start_bot_task(
    conversations: Conversations,
    bot: BotConfig,
    *,
    prompt: str,
    cwd: str,
    title: str | None,
    session_id: str | None,
    resumed: TaskRecord | None,
    access: Literal["read", "write"],
    options: dict[str, ProviderOption],
    isolation_auto: bool,
    manager_model: str | None,
    manager_session_id: str | None,
    include_memory_hint: bool = True,
    bot_memory_mode: BotMemoryMode = "auto",
    keep_warm: bool = True,
    boss_bot: bool = False,
) -> tuple[InvocationRequest, TaskStart]:
    manager_workspace = (
        conversations.new_manager_session(manager_session_id) if session_id is None else None
    )
    check_resumed_cwd_not_redirected(Path(cwd), resumed)
    resumed_acquired = None
    hold = None
    if not Path(cwd).is_dir() and resumed is not None:
        validate_invocation_inputs(
            bot.provider, prompt, Path(cwd), session_id, require_cwd_dir=False
        )
        resumed_acquired = await conversations.acquire_resumed_isolation(
            Path(cwd), resumed, manager_session_id
        )
    reserved_id: str | None = None
    try:
        base_request = InvocationRequest(
            provider=bot.provider,
            prompt=prompt,
            cwd=Path(cwd),
            session_id=session_id,
            provider_options=options,
            read_only=access == "read",
            account=bot.account,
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
                    isolation_requested=isolation_auto,
                    isolation_ref=None,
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
        shared_dir = default_shared_dir(bot)
        delegation = conversations.collab.delegation
        # Memory import and Dream runs only do their own work; they never dispatch.
        spec = delegation.root_spec(bot, reserved_id) if bot_memory_mode == "auto" else None
        memory_dirs = (bot.local_dir(), shared_dir)
        worker_env = await conversations.collab.register_worker_channel(
            invocation_id=reserved_id,
            workspace_id=ws_id,
            conversation_id="",
            isolated_root=isolated_root,
            bot_memory=memory_dirs,
            delegation=spec,
            resume_session=(bot.provider, session_id) if session_id else None,
        )
        bot_context = delegation.bot_context(
            bot, spec, worker_env, include_memory_hint=include_memory_hint
        )
        request = replace(base_request, bot_context=bot_context)
        hold = replace(hold, request=replace(hold.request, bot_context=bot_context))
        on_turn_complete = on_cancel = None
        lineage = None
        if spec is not None:
            on_turn_complete, on_cancel = delegation.track(
                reserved_id,
                spec,
                workspace_id=ws_id,
                conversation_id="",
                bot_memory=memory_dirs,
                isolated_root=isolated_root,
                allow_ask=True,
                task_backed=True,
            )
            lineage = TaskLineage(
                invocation_id=reserved_id, root_invocation_id=reserved_id, delegation_depth=1
            )
        started = conversations.start_task(
            request,
            title if title is not None else _title_from_prompt(prompt),
            None,
            manager_model=manager_model,
            manager_session_id=manager_session_id,
            role=bot.name or bot.id,
            seat=None,
            access=access,
            isolation_requested=isolation_auto,
            hold=hold,
            manager_workspace=manager_workspace,
            reserved_id=reserved_id,
            worker_channel_env=worker_env,
            bot=bot.id,
            bot_dir=str(bot.local_dir()),
            bot_memory_mode=bot_memory_mode,
            lineage=lineage,
            on_turn_complete=on_turn_complete,
            on_cancel=on_cancel,
            keep_warm=keep_warm,
        )
        actual_ws = conversations.records[started.conversation_id].state.manager_session
        conversations.collab.sidecar.bind_conversation(
            started.invocation_id, started.conversation_id, workspace_id=actual_ws
        )
        delegation.bind_conversation(started.invocation_id, started.conversation_id)
        if boss_bot:
            conversations.collab.register_boss_bot_invocation(started.invocation_id)
    except BaseException:
        if reserved_id is not None:
            conversations.collab.delegation.untrack(reserved_id)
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
    *,
    prompt: str,
    cwd: str | None,
    title: str | None,
    session_id: str | None,
    access: Literal["read", "write"],
    manager_session_id: str | None,
    manager_model: str | None,
    include_memory_hint: bool = True,
    bot_memory_mode: BotMemoryMode = "auto",
    keep_warm: bool = True,
    boss_bot: bool = False,
) -> TaskStartPayload:
    conversations = _conversations(ctx)
    manager = _manager(ctx)
    options, applied = _bot_provider_options(bot)
    if access == "read":
        applied.append(READ_ONLY_APPLIED)
    try:
        resolved_cwd, resumed = _resolve_bot_resume(
            conversations, bot, session_id, cwd, manager_session_id
        )
        provider_health.check(
            conversations.root,
            [(bot.provider, bot.account, bot.model)],
            resume=session_id is not None,
        )
        async with writer_start(ctx, manager_session_id, access):
            isolation_auto = await _needs_auto_isolation(
                conversations, resolved_cwd, access, session_id, manager_session_id
            )
            request, started = await _acquire_and_start_bot_task(
                conversations,
                bot,
                prompt=prompt,
                cwd=resolved_cwd,
                title=title,
                session_id=session_id,
                resumed=resumed,
                access=access,
                options=options,
                isolation_auto=isolation_auto,
                manager_model=manager_model,
                manager_session_id=manager_session_id,
                include_memory_hint=include_memory_hint,
                bot_memory_mode=bot_memory_mode,
                keep_warm=keep_warm,
                boss_bot=boss_bot,
            )
    except ToolError:
        raise
    except AccountCapacityError as exc:
        raise ToolError(str(exc)) from exc
    except ValueError as exc:
        raise invocation_request_error(bot.provider, exc) from exc
    except OSError as exc:
        raise ToolError(
            f"Unable to prepare or save the bot task: {exc}. Check permissions and free disk "
            "space for the cwd and the AgentNave data directory, then retry."
        ) from exc
    if isolation_auto:
        applied.append(AUTO_ISOLATION_APPLIED)
    payload = await task_start_payload(ctx, manager, request, started, access, applied)
    payload["bot"] = bot.id
    payload["account_kind"] = "clean"
    return payload


async def _wait_for_bot(
    ctx: Context[Runtime],
    payload: TaskStartPayload,
    handle: str,
    manager_session_id: str | None,
    *,
    tool_name: str,
) -> None:
    request = wait_task_request(tool_name)
    if request is not None:
        arguments = WaitArguments([handle], True, None, manager_session_id, None, gather=True)
        request.task = start_wait_task(ctx, arguments, receipt=dict(payload))
        return
    await until_gathered([handle], manager_session_id, ctx, runtime.WAIT_SECONDS)
    with anyio.CancelScope(shield=True):
        waited = await gather_wait([handle], manager_session_id, ctx)
        await deliver_gathered(payload, waited, [handle], manager_session_id, ctx)


def _point_bot_at_wait(
    ctx: Context[Runtime], payload: TaskStartPayload, manager_session_id: str | None
) -> None:
    conversations = _conversations(ctx)
    ctx.request_context.lifespan_context.refresh_inbox()
    if unreceived := _unreceived(conversations, manager_session_id):
        payload["unreceived"] = unreceived
    payload["next"] = runtime.wait_guidance(
        ctx=ctx, boss_key=conversations.boss_key_of(manager_session_id)
    )


async def start_bot(
    bot: Annotated[str, Field(min_length=1, description="Configured bot id from bots.json.")],
    prompt: Annotated[
        str, Field(min_length=1, description="Self-contained task brief for this bot.")
    ],
    cwd: Annotated[
        str | None, Field(min_length=1, description="Absolute working directory.")
    ] = None,
    title: Annotated[str | None, AfterValidator(_short_title)] = None,
    session_id: Annotated[
        str | None,
        Field(min_length=1, description="Resume an earlier native session of this same bot."),
    ] = None,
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
    """Start or resume a configured Bot on its clean account with its persona and layered memory.
    Pass the bot id, a self-contained prompt, and an absolute cwd (omit cwd only when resuming
    this bot's session_id). Set access='write' for file edits so concurrent writes auto-isolate.
    Receive results, cancel, or answer native prompts with wait, cancel, and answer_prompt."""
    conversations = _conversations(ctx)
    if bot == STEWARD_BOT_ID:
        raise ToolError(
            "Steward bot is only available in the AgentNave App direct chat, not via start_bot."
        )
    config = _resolve_registered_bot(bot, conversations.root)
    payload = await _launch_bot_task(
        ctx,
        config,
        prompt=prompt,
        cwd=cwd,
        title=title,
        session_id=session_id,
        access=access,
        manager_session_id=manager_session_id,
        manager_model=manager_model,
        boss_bot=True,
    )
    if handle := payload.get("invocation_id"):
        if wait:
            await _wait_for_bot(ctx, payload, handle, manager_session_id, tool_name="start_bot")
        else:
            _point_bot_at_wait(ctx, payload, manager_session_id)
    return CallToolResult(content=[], structured_content=dict(payload))


def _resolve_room_and_bots(room_id: str, root: Path) -> tuple[BotRoomConfig, dict[str, BotConfig]]:
    try:
        rooms_doc = read_bot_rooms(root)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if rooms_doc is None or not rooms_doc.rooms:
        raise ToolError("No bot rooms are configured in bot-rooms.json.")
    room = next((item for item in rooms_doc.rooms if item.id == room_id), None)
    if room is None:
        raise ToolError(f"Unknown bot room {room_id!r}.")
    for bot_id in room.bots:
        _require_steward_enabled(bot_id, root)
    bots_by_id = {bot_id: _resolve_registered_bot(bot_id, root) for bot_id in room.bots}
    return room, bots_by_id


def _select_room_targets(
    room: BotRoomConfig, mentions: list[str] | None, all_members: bool
) -> tuple[list[str], bool]:
    if room.kind == "direct":
        return list(room.bots), False
    normalized = [item.strip() for item in (mentions or ()) if item.strip()]
    if all_members or any(item.lower() in {"all", "everyone"} for item in normalized):
        return list(room.bots), True
    if normalized:
        unknown = [item for item in normalized if item not in room.bots]
        if unknown:
            raise ToolError(
                f"Mentioned bot(s) not in room {room.id!r}: {', '.join(unknown)}. "
                f"Members: {', '.join(room.bots)}."
            )
        return list(dict.fromkeys(normalized)), False
    if room.lead_bot:
        return [room.lead_bot], False
    raise ToolError(
        f"Room {room.id!r} has no lead_bot; specify mentions (@bot) or set all_members=true."
    )


def _room_seat_cwd(room: BotRoomConfig, bot: BotConfig) -> Path:
    """Resolve one room seat's cwd: shared room.cwd when configured, else the bot's own home dir
    so bots in a multi-bot room never inherit another bot's native CLAUDE.md/AGENTS.md."""
    cwd = Path(room.cwd) if room.cwd else bot.local_dir()
    if not cwd.is_dir():
        raise ToolError(f"Bot room working directory does not exist: {cwd}")
    return cwd


def _verify_existing_bot_room(
    conversations: Conversations,
    group_id: str,
    room: BotRoomConfig,
    bots_by_id: dict[str, BotConfig],
    target_ids: list[str],
    *,
    manager_session_id: str | None = None,
) -> None:
    record = conversations.records.get(group_id)
    if record is None:
        conversations.scan()
        record = conversations.records.get(group_id)
    if record is None:
        raise ToolError(f"Unknown bot room conversation_id: {group_id}")
    state = record.state
    if state.kind != "show" or state.host != BOT_ROOM_HOST:
        raise ToolError(f"conversation_id {group_id!r} is not a bot room.")
    conversations.check_group_owner(group_id, manager_session_id)
    if any(seat.room_id != room.id for seat in state.seats):
        raise ToolError(f"conversation_id {group_id!r} does not belong to bot room {room.id!r}.")
    if conversations.has_running_round(group_id):
        raise ToolError("this group already has a running round; wait for or cancel it")
    seat_ids = {seat.id for seat in state.seats}
    if seat_ids != set(room.bots) or not set(target_ids).issubset(seat_ids):
        raise ToolError(
            f"Bot room {room.id!r} configuration changed: members do not match "
            f"conversation_id {group_id!r}; start a new conversation."
        )
    # Before per-seat home dirs, a room without its own cwd ran every seat in the first bot's
    # dir (state.cwd); such seats move to their own dir instead of failing the resume.
    legacy_shared_cwd = (
        room.cwd is None
        and state.cwd is not None
        and any(same_local_path(state.cwd, bot.local_dir()) for bot in bots_by_id.values())
    )
    migrated_cwds: dict[str, Path] = {}
    for seat in state.seats:
        bot = bots_by_id[seat.id]
        expected_cwd = _room_seat_cwd(room, bot)
        expected_options, _ = _bot_provider_options(bot)
        changed = (
            seat.access != room.access
            or seat.provider != bot.provider
            or seat.account != bot.account
            or dict(seat.provider_options) != expected_options
            or not same_local_path(seat.bot_dir or "", bot.local_dir())
        )
        if not changed and not same_local_path(seat.cwd, expected_cwd):
            if legacy_shared_cwd and same_local_path(seat.cwd, state.cwd or ""):
                migrated_cwds[seat.id] = expected_cwd
            else:
                changed = True
        if changed:
            raise ToolError(
                f"Bot room {room.id!r} configuration changed since conversation {group_id!r} "
                "was opened; start a new conversation."
            )
    if migrated_cwds:
        conversations.migrate_bot_room_seat_cwds(
            group_id, migrated_cwds, manager_session_id=manager_session_id
        )


async def _prepare_room_seat_channels(
    conversations: Conversations,
    group_id: str,
    room: BotRoomConfig,
    target_ids: list[str],
    bots_by_id: dict[str, BotConfig],
    manager_session_id: str | None,
) -> tuple[dict[str, str], dict[str, str], dict[str, tuple[str, dict[str, str]]], dict[str, Hooks]]:
    record = conversations.records.get(group_id)
    ws_id = (
        (record.state.manager_session if record is not None else None)
        or conversations.workspace_id(manager_session_id)
        or ""
    )
    bot_contexts: dict[str, str] = {}
    bot_dirs: dict[str, str] = {}
    seat_channels: dict[str, tuple[str, dict[str, str]]] = {}
    seat_hooks: dict[str, Hooks] = {}
    registered_ids: list[str] = []
    delegation = conversations.collab.delegation
    try:
        for bot_id in target_ids:
            bot = bots_by_id[bot_id]
            local_dir = bot.local_dir()
            memory_dirs = (local_dir, default_shared_dir(bot))
            reserved_id = str(uuid.uuid4())
            spec = delegation.root_spec(bot, reserved_id)
            allow_propose_bot = bot_id == STEWARD_BOT_ID and room.kind == "direct"
            seat_session = record.state.sessions.get(bot_id) if record is not None else None
            seat_session_id = (seat_session.session_id or "").strip() if seat_session else ""
            worker_env = await conversations.collab.register_worker_channel(
                invocation_id=reserved_id,
                workspace_id=ws_id,
                conversation_id=group_id,
                isolated_root=None,
                bot_memory=memory_dirs,
                delegation=spec,
                allow_propose_bot=allow_propose_bot,
                resume_session=(bot.provider, seat_session_id) if seat_session_id else None,
            )
            registered_ids.append(reserved_id)
            bot_contexts[bot_id] = delegation.bot_context(
                bot, spec, worker_env, allow_propose_bot=allow_propose_bot
            )
            bot_dirs[bot_id] = str(local_dir)
            seat_channels[bot_id] = (reserved_id, worker_env)
            if spec is not None:
                seat_hooks[bot_id] = delegation.track(
                    reserved_id,
                    spec,
                    workspace_id=ws_id,
                    conversation_id=group_id,
                    bot_memory=memory_dirs,
                    isolated_root=None,
                    allow_ask=True,
                    task_backed=False,
                    allow_propose_bot=allow_propose_bot,
                )
    except BaseException:
        _release_room_channels(conversations, registered_ids)
        raise
    return bot_contexts, bot_dirs, seat_channels, seat_hooks


def _release_room_channels(conversations: Conversations, reserved_ids: Iterable[str]) -> None:
    for reserved_id in reserved_ids:
        conversations.collab.delegation.untrack(reserved_id)
        conversations.collab.revoke_worker_channel(reserved_id)


def _open_bot_room_show(
    conversations: Conversations,
    room: BotRoomConfig,
    bots_by_id: dict[str, BotConfig],
    manager_session_id: str | None,
) -> tuple[str, list[GroupSeatPayload]]:
    room_cwd = _room_seat_cwd(room, bots_by_id[room.bots[0]])
    seats: list[GroupSeat] = []
    opened: list[GroupSeatPayload] = []
    for bot_id in room.bots:
        bot = bots_by_id[bot_id]
        seat_cwd = _room_seat_cwd(room, bot)
        options, applied = _bot_provider_options(bot)
        seats.append(
            GroupSeat(
                id=bot.id,
                provider=bot.provider,
                provider_options=options,
                cwd=seat_cwd,
                role=bot.name or bot.id,
                access=room.access,
                account=bot.account,
                account_label=accounts.label_of(bot.account),
                bot_id=bot.id,
                bot_dir=str(bot.local_dir()),
                room_id=room.id,
            )
        )
        seat_payload: GroupSeatPayload = {
            "id": bot.id,
            "bot": bot.id,
            "provider": bot.provider,
            "account": bot.account,
            "cwd": str(seat_cwd),
            "model": bot.model,
            "role": bot.name or bot.id,
            "access": room.access,
            "defaults_applied": applied,
        }
        if bot.effort is not None:
            seat_payload["effort"] = bot.effort
        opened.append(seat_payload)
    record = conversations.open_show(
        room.title,
        room_cwd,
        seats,
        review=False,
        isolated=False,
        manager_session_id=manager_session_id,
        host=BOT_ROOM_HOST,
    )
    return record.state.id, opened


async def run_bot_room(
    room_id: Annotated[str, Field(min_length=1)],
    prompt: Annotated[str, Field(min_length=1)],
    mentions: list[str] | None = None,
    all_members: bool = False,
    is_winding_down: bool = False,
    conversation_id: str | None = None,
    wait: bool = False,
    manager_session_id: ManagerSessionId = None,
    *,
    ctx: Context[Runtime],
) -> ShowRunPayload:
    """Internal hidden tool for direct and on-demand group Bot rooms (ADR-0144)."""
    conversations = _conversations(ctx)
    room, bots_by_id = _resolve_room_and_bots(room_id, conversations.root)
    target_ids, allow_pass = _select_room_targets(room, mentions, all_members)
    opened: list[GroupSeatPayload] | None = None
    group_id = conversation_id
    if group_id is not None:
        try:
            _verify_existing_bot_room(
                conversations,
                group_id,
                room,
                bots_by_id,
                target_ids,
                manager_session_id=manager_session_id,
            )
        except (ValueError, OSError) as exc:
            raise ToolError(str(exc)) from exc
    else:
        group_id, opened = _open_bot_room_show(conversations, room, bots_by_id, manager_session_id)
    bot_contexts, bot_dirs, seat_channels, seat_hooks = await _prepare_room_seat_channels(
        conversations, group_id, room, target_ids, bots_by_id, manager_session_id
    )
    reserved_ids = [reserved_id for reserved_id, _env in seat_channels.values()]
    try:
        round_ = conversations.run(
            group_id,
            target_ids,
            "parallel",
            prompt,
            {},
            manager_session_id=manager_session_id,
            allow_pass=allow_pass,
            is_winding_down=is_winding_down,
            speaker_label="user",
            bot_contexts=bot_contexts,
            bot_dirs=bot_dirs,
            seat_channels=seat_channels,
            seat_hooks=seat_hooks,
        )
    except KeyError as exc:
        _release_room_channels(conversations, reserved_ids)
        raise ToolError(f"Unknown bot room conversation_id: {group_id}") from exc
    except (ValueError, OSError) as exc:
        _release_room_channels(conversations, reserved_ids)
        raise ToolError(str(exc)) from exc
    except BaseException:
        _release_room_channels(conversations, reserved_ids)
        raise
    payload: ShowRunPayload = {
        "group_id": group_id,
        "round": round_payload(round_, _manager(ctx), "started", include_output=False),
    }
    if opened is not None:
        payload["members"] = opened
    ctx.request_context.lifespan_context.refresh_inbox()
    return await waited_dispatch(payload, round_.id, wait, manager_session_id, ctx)


def _memory_target_dir(
    bot_id: str | None, scope: Literal["private", "shared"], root: Path
) -> tuple[Path, str, int, BotConfig | None]:
    if scope == "shared":
        bot_cfg = _resolve_registered_bot(bot_id, root) if bot_id else None
        return (
            default_shared_dir(bot_cfg),
            SHARED_DIR_NAME,
            DEFAULT_PROFILE_LIMIT_BYTES,
            bot_cfg,
        )
    if not bot_id:
        raise ToolError("bot is required for private scope memory actions.")
    bot_cfg = _resolve_registered_bot(bot_id, root)
    limit = bot_cfg.profile_limit_bytes or DEFAULT_PROFILE_LIMIT_BYTES
    return bot_cfg.local_dir(), bot_cfg.id, limit, bot_cfg


def _read_optional_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes() if path.is_file() else b""
    except OSError:
        return b""


def _read_updates(target_dir: Path) -> list[dict[str, object]]:
    try:
        path = resolve_within_dir(target_dir, "updates.json")
        if not path.is_file():
            return []
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, list):
            return []
        return [
            cast(dict[str, object], item)
            for item in cast(list[object], loaded)
            if isinstance(item, dict)
        ]
    except (OSError, ValueError):
        return []


async def bot_memory_action(
    action: Literal[
        "overview",
        "resolve_pending",
        "promote_to_shared",
        "recall",
        "start_import",
        "start_dream",
        "apply_dream",
    ],
    bot: str | None = None,
    scope: Literal["private", "shared"] = "private",
    item_id: str | None = None,
    decision: Literal["approve", "reject"] | None = None,
    fact_ids: list[str] | None = None,
    query: str | None = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    raw_text: str | None = None,
    new_profile: str | None = None,
    summary_text: str | None = None,
    expected_profile_sha: str | None = None,
    dream_id: str | None = None,
    expected_dir: str | None = None,
    wait: bool = False,
    manager_session_id: ManagerSessionId = None,
    *,
    ctx: Context[Runtime],
) -> dict[str, Any]:
    """Internal hidden tool for Bot memory inspection, review, promotion, import, and Dream."""
    conversations = _conversations(ctx)
    root = conversations.root
    if action == "overview":
        target_dir, _scope_key, profile_limit, _ = _memory_target_dir(bot, scope, root)
        try:
            ensure_safe_memory_root(target_dir)
            profile_path = resolve_within_dir(target_dir, "PROFILE.md")
            profile_raw = _read_optional_bytes(profile_path)
            return {
                "scope": scope,
                "bot": bot,
                "dir": str(target_dir),
                "profile": profile_raw.decode("utf-8", "ignore"),
                "profile_sha": hashlib.sha256(profile_raw).hexdigest(),
                "profile_limit_bytes": profile_limit,
                "facts": list_log_facts(target_dir),
                "pending": list_pending(target_dir),
                "updates": _read_updates(target_dir),
                "dream_needed": check_dream_needed(target_dir),
                "export_prompt": IMPORT_EXPORT_PROMPT,
            }
        except (OSError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
    if action == "resolve_pending":
        if not item_id or decision is None:
            raise ToolError(
                "resolve_pending requires item_id and decision ('approve' or 'reject')."
            )
        target_dir, scope_key, profile_limit, _ = _memory_target_dir(bot, scope, root)
        try:
            updated = resolve_pending(
                target_dir,
                item_id,
                decision,
                scope_key=scope_key,
                profile_limit_bytes=profile_limit,
                data_root=root,
            )
        except (OSError, TimeoutError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return {"item": updated}
    if action == "promote_to_shared":
        if not bot or not fact_ids:
            raise ToolError("promote_to_shared requires bot and non-empty fact_ids.")
        config = _resolve_registered_bot(bot, root)
        try:
            result = promote_facts_to_shared(config, fact_ids, data_root=root)
        except (OSError, TimeoutError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return {"result": result}
    if action == "recall":
        if not bot or not query or not query.strip():
            raise ToolError("recall requires bot and a non-empty query.")
        config = _resolve_registered_bot(bot, root)
        try:
            matches = recall_memories(
                config.local_dir(), default_shared_dir(config), query, limit=limit
            )
        except (OSError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return {"matches": matches}
    if action == "apply_dream":
        target_dir, scope_key, profile_limit, _ = _memory_target_dir(bot, scope, root)
        try:
            applied = apply_dream_result(
                target_dir,
                scope_key=scope_key,
                new_profile=new_profile,
                forget_fact_ids=fact_ids or (),
                summary_text=summary_text,
                profile_limit_bytes=profile_limit,
                data_root=root,
                expected_profile_sha=expected_profile_sha,
                dream_id=dream_id,
                expected_dir=expected_dir,
            )
        except (OSError, TimeoutError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return applied
    if action in ("start_import", "start_dream"):
        if not bot:
            raise ToolError(f"{action} requires bot.")
        _require_steward_enabled(bot, root)
        config = _resolve_registered_bot(bot, root)
        bot_dir = config.local_dir()
        if not bot_dir.is_dir():
            raise ToolError(f"Bot directory does not exist: {bot_dir}")
        backup_path: str | None = None
        base_profile_sha: str | None = None
        dream_run_id: str | None = None
        dream_target_dir: str | None = None
        memory_mode: BotMemoryMode = "disabled"
        try:
            if action == "start_import":
                if raw_text is None or not raw_text.strip():
                    raise ToolError("start_import requires non-empty raw_text.")
                label = "跨 Bot 全局记忆" if scope == "shared" else (config.name or config.id)
                task_prompt = build_import_prompt(raw_text, target_label=label)
                if scope == "shared":
                    task_prompt += (
                        "\n所有提议写入跨 Bot 全局记忆：请统一使用 `记忆[全局][档案]：内容` "
                        "或 `记忆[全局][日志]：内容`。"
                    )
                    memory_mode = "shared_pending_only"
                else:
                    memory_mode = "private_pending_only"
                title = f"导入记忆 · {config.name or config.id}"
            else:
                target_dir, _scope_key, limit_bytes, _ = _memory_target_dir(bot, scope, root)
                ensure_safe_memory_root(target_dir)
                if scope == "shared":
                    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                    ensure_safe_memory_root(target_dir)
                dream_run_id, backup_dir, base_profile_sha, task_prompt = prepare_dream(
                    target_dir,
                    profile_limit_bytes=limit_bytes,
                    data_root=root,
                )
                backup_path = str(backup_dir)
                dream_target_dir = str(target_dir)
                memory_mode = "disabled"
                target_name = "跨 Bot 全局记忆" if scope == "shared" else (config.name or config.id)
                title = f"整理记忆 · {target_name}"
        except (OSError, TimeoutError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        payload = await _launch_bot_task(
            ctx,
            config,
            prompt=task_prompt,
            cwd=str(bot_dir),
            title=title,
            session_id=None,
            access="read",
            manager_session_id=manager_session_id,
            manager_model=None,
            include_memory_hint=action == "start_import",
            bot_memory_mode=memory_mode,
            keep_warm=False,
        )
        if handle := payload.get("invocation_id"):
            if wait:
                await _wait_for_bot(
                    ctx, payload, handle, manager_session_id, tool_name="bot_memory_action"
                )
            else:
                _point_bot_at_wait(ctx, payload, manager_session_id)
        out: dict[str, Any] = dict(payload)
        if backup_path is not None:
            out["backup"] = backup_path
        if base_profile_sha is not None:
            out["base_profile_sha"] = base_profile_sha
        if dream_run_id is not None:
            out["dream_id"] = dream_run_id
        if dream_target_dir is not None:
            out["target_dir"] = dream_target_dir
        if action == "start_dream":
            out["scope"] = scope
        return out
    raise ToolError(f"Unsupported action: {action}")
