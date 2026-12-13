"""MCP entrypoints for Bots and Bot memory operations (ADR-0144, ADR-0153)."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal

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
from agentnave.bots import (
    DEFAULT_PROFILE_LIMIT_BYTES,
    STEWARD_BOT_ID,
    BotConfig,
    build_bot_context,
    ensure_safe_memory_root,
    read_bots,
    resolve_within_dir,
    verify_bot_account,
)
from agentnave.collab.service import worker_cli_command
from agentnave.collab.sidecar import ENV_PYTHON
from agentnave.conversations import Conversations, TaskStart
from agentnave.mcp_gather import point_at_wait, wait_for_handles
from agentnave.mcp_payloads import TaskStartPayload
from agentnave.mcp_runtime import (
    ManagerModel,
    ManagerSessionId,
    Runtime,
    _conversations,
    _manager,
    _short_title,
    invocation_request_error,
)
from agentnave.mcp_tasks import (
    AUTO_ISOLATION_APPLIED,
    task_start_payload,
    writer_start,
)
from agentnave.members import (
    PermissionFileError,
    ProviderOption,
    apply_permission,
    read_permissions,
    validate_provider_options,
)
from agentnave.models import InvocationRequest, validate_invocation_inputs
from agentnave.store import BotMemoryMode, Record, TaskRecord
from agentnave.task_isolation import check_resumed_cwd_not_redirected, shares_work_tree
from agentnave.task_start import READ_ONLY_APPLIED, check_session_account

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
    session_id: str | None,
    cwd: str | None,
    manager_session_id: str | None,
) -> tuple[str, TaskRecord | None]:
    resumed: TaskRecord | None = None
    if session_id is not None:
        resumed = conversations.resume_task(session_id, bot.provider, manager_session_id)
        recorded = conversations.session_records(session_id)
        if _session_belongs_to_show(recorded, session_id, bot.provider):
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
        check_session_account(recorded, session_id, bot.provider, bot.account)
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
        memory_dirs = conversations.bot_memory_dirs(bot)
        worker_env = await conversations.collab.register_worker_channel(
            invocation_id=reserved_id,
            workspace_id=ws_id,
            conversation_id="",
            isolated_root=isolated_root,
            bot_memory=memory_dirs,
            resume_session=(bot.provider, session_id) if session_id else None,
        )
        bot_context = build_bot_context(
            bot,
            persona_filename=get_adapter(bot.provider).persona_filename,
            worker_command=worker_cli_command(worker_env.get(ENV_PYTHON)),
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
    *,
    prompt: str,
    cwd: str | None,
    title: str | None,
    session_id: str | None,
    access: Literal["read", "write"],
    manager_session_id: str | None,
    manager_model: str | None,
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
    """Start or resume a configured Bot on its clean account with its persona and own memory.
    Pass the bot id, a self-contained prompt, and an absolute cwd (omit cwd only when resuming
    this bot's session_id). Set access='write' for file edits so concurrent writes auto-isolate.
    Receive results, cancel, or answer native prompts with wait, cancel, and answer_prompt."""
    from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

    conversations = _conversations(ctx)
    try:
        ensure_new_work_allowed(conversations.root, action="启动或续接 Bot")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    if bot == STEWARD_BOT_ID:
        raise ToolError(
            "Steward bot is retired and retained read-only; it cannot be started via start_bot."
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


def _memory_overview(config: BotConfig) -> dict[str, Any]:
    target_dir = config.local_dir()
    try:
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
        }
    except (OSError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


async def bot_memory_action(
    action: Literal["overview", "recall", "save_profile", "start_import"],
    bot: str | None = None,
    query: str | None = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    raw_text: str | None = None,
    new_profile: str | None = None,
    expected_profile_sha: str | None = None,
    wait: bool = False,
    manager_session_id: ManagerSessionId = None,
    *,
    ctx: Context[Runtime],
) -> dict[str, Any]:
    """Internal hidden tool for Bot memory: inspect, recall, save the profile, and import."""
    conversations = _conversations(ctx)
    root = conversations.root
    config = _memory_bot(bot, root)
    if action == "overview":
        return _memory_overview(config)
    if action == "recall":
        if not query or not query.strip():
            raise ToolError("recall requires a non-empty query.")
        try:
            private, general = conversations.bot_memory_dirs(config)
            # Resolved like the worker channel's recall, so a root reached through a system
            # link such as /tmp still matches the files found under it.
            matches = recall_memories(private.resolve(), general.resolve(), query, limit=limit)
        except (OSError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return {"matches": matches}
    if action == "save_profile":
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
    bot_dir = config.local_dir()
    if not bot_dir.is_dir():
        raise ToolError(f"Bot directory does not exist: {bot_dir}")
    if raw_text is None or not raw_text.strip():
        raise ToolError("start_import requires non-empty raw_text.")
    try:
        task_prompt = build_import_prompt(raw_text, target_label=config.name or config.id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    payload = await _launch_bot_task(
        ctx,
        config,
        prompt=task_prompt,
        cwd=str(bot_dir),
        title=f"导入记忆 · {config.name or config.id}",
        session_id=None,
        access="read",
        manager_session_id=manager_session_id,
        manager_model=None,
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
