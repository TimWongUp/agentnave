"""Agent-only STDIO MCP server for local CLI subagents."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal, NotRequired, TypedDict, cast, get_args

from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AfterValidator, Field

from agentnave import account_limits, accounts, provider_health
from agentnave import mcp_runtime as runtime
from agentnave.adapters import get_adapter
from agentnave.conversations import (
    Conversations,
    Decision,
    entry_message_id,
)
from agentnave.group import GroupSeat, Round
from agentnave.handover import handover_dispatch_warning
from agentnave.host import Host
from agentnave.manager_identity import model_warnings
from agentnave.mcp_payloads import (
    CommittedEntryPayload,
    GroupSeatPayload,
    ShowRunPayload,
)
from agentnave.mcp_runtime import (
    GroupSeatSpec,
    ManagerModel,
    ManagerSessionId,
    Runtime,
    _committed_payload,
    _conversations,
    _rejected,
    _review_map,
    _short_title,
    round_payload,
)
from agentnave.mcp_tasks import waited_dispatch
from agentnave.member_names import seat_identity
from agentnave.members import (
    CapacityError,
    MemberFile,
    MemberFileError,
    PermissionFile,
    PermissionFileError,
    ProviderName,
    SettingsFileError,
    app_meeting,
    apply_member,
    meeting_seat_set,
    read_members,
    read_permissions,
)
from agentnave.models import InvocationRequest, ProviderOption
from agentnave.orchestration_roles import MeetingSeatChoice
from agentnave.seat_fallbacks import (
    SeatFallback,
    _discussion_choice_state,  # pyright: ignore[reportPrivateUsage]
    select_meeting_choice,
)
from agentnave.store import BOT_ROOM_HOST
from agentnave.task_start import (
    PROVIDER_TASK_INSTRUCTIONS_APPLIED,
    READ_ONLY_APPLIED,
)
from agentnave.transport.references import ForwardMode, ForwardSpecs

ROUND_WAIT = (
    "false (default) returns round_id at once; wait on it separately. true is kept for "
    f"compatibility: it runs one wait on this round_id now (up to {runtime.WAIT_SECONDS}s) and returns it in wait, "
    "which may report prompts, blockers or elapsed time before the round ends."
)


def _add_started(
    payload: ShowRunPayload,
    conversations: Conversations,
    round_: Round,
    *,
    warn_handover: bool = True,
) -> None:
    manager_session_id = conversations.records[round_.group.id].state.manager_session
    payload["round"] = round_payload(
        round_,
        conversations.manager,
        "started",
        deliver=False,
        include_running_output=False,
        reviews=_review_map(conversations, round_),
        identities=conversations.round_identities(round_),
        entries=conversations.committed_entries(round_.group.id, round_.number),
    )
    message = next(
        entry
        for entry in reversed(round_.group.entries)
        if entry.kind == "task" and entry.round == round_.number
    )
    warnings = model_warnings(
        conversations.host, message, manager_session_id, conversations.model_warned
    )
    if warn_handover:
        warnings.extend(
            handover_dispatch_warning(
                conversations, manager_session_id, current_round=(round_.group.id, round_.number)
            )
        )
    warnings.extend(
        accounts.dispatch_warnings(
            conversations.host,
            [
                (seat.provider, seat.account)
                for seat in (round_.group.seats[run.seat_id] for run in round_.runs)
            ],
        )
    )
    warnings.extend(warning for run in round_.runs for warning in run.transport_warnings)
    if warnings:
        payload["warnings"] = list(dict.fromkeys(warnings))


async def _retry_seats(
    conversations: Conversations,
    group_id: str,
    seat_ids: list[str],
    manager_session_id: str | None,
) -> tuple[ShowRunPayload, str]:
    try:
        await conversations.claim_seats(group_id, seat_ids)
        try:
            round_ = conversations.retry(group_id, seat_ids, manager_session_id=manager_session_id)
        except BaseException:
            conversations.drop_seat_claims(group_id, seat_ids)
            raise
    except KeyError as exc:
        raise ToolError("Unknown group_id; use list.") from exc
    except (OSError, ValueError) as exc:
        if isinstance(exc, (SettingsFileError, CapacityError)):
            raise ToolError(str(exc)) from exc
        raise _rejected(exc) from exc
    payload: ShowRunPayload = {"group_id": group_id}
    _add_started(payload, conversations, round_, warn_handover=False)
    return payload, round_.id


def _select_meeting_seats(
    members: list[GroupSeatSpec],
    *,
    document: MemberFile | None,
    permissions: PermissionFile | None,
    root: Path,
) -> list[tuple[MeetingSeatChoice, dict[str, ProviderOption], list[str], SeatFallback | None]]:
    """Reserve fixed seats' concurrency slots before evaluating fallback seats, keeping order."""
    has_fallbacks = any(seat.fallbacks for seat in members)
    if not has_fallbacks:
        return [
            (MeetingSeatChoice(provider=seat.provider, account=seat.account), {}, [], None)
            for seat in members
        ]
    remaining_slots, limits = account_limits.bucket_remaining_slots(
        (choice.provider, choice.account)
        for seat in members
        for choice in [
            MeetingSeatChoice(provider=seat.provider, account=seat.account),
            *seat.fallbacks,
        ]
    )
    health = provider_health.active(root)

    def _installed(provider: str) -> bool:
        return get_adapter(provider).is_installed()

    selected: list[
        tuple[MeetingSeatChoice, dict[str, ProviderOption], list[str], SeatFallback | None] | None
    ] = [None] * len(members)
    fixed_first = [
        *[
            i
            for i, seat in enumerate(members)
            if not seat.fallbacks or "model" in seat.provider_options
        ],
        *[
            i
            for i, seat in enumerate(members)
            if seat.fallbacks and "model" not in seat.provider_options
        ],
    ]
    for index in fixed_first:
        seat = members[index]
        selected[index] = select_meeting_choice(
            MeetingSeatChoice(provider=seat.provider, account=seat.account),
            seat.fallbacks,
            seat.provider_options,
            document=document,
            permissions=permissions,
            excluded=runtime.EXCLUDED_PROVIDERS,
            installed=_installed,
            health=health,
            remaining_slots=remaining_slots,
            limits=limits,
        )
    return [item for item in selected if item is not None]


# What a caller may still choose for an isolated seat; the App's tier and defaults decide the
# rest, and the meeting prompt, not the service, keeps the seats to answering (ADR-0136).
_ISOLATED_SEAT_OPTIONS = frozenset({"model", "effort", "provider"})


def _check_isolated_options(members: list[GroupSeatSpec]) -> None:
    for seat in members:
        if extra := sorted(set(seat.provider_options) - _ISOLATED_SEAT_OPTIONS):
            raise ValueError(
                f"isolated seat {seat.id} options may set only model and effort "
                f"(and a model backend's provider), not {', '.join(extra)}"
            )


APP_MEETING_APPLIED = "members (App meeting seats)"
APP_MEETING_AUTOFILL_APPLIED = "seat (auto-filled from discussion members)"
_NO_APP_MEETING = (
    "members was omitted but the App has no meeting seats for this host; pass members."
)


def _discussion_candidates(document: MemberFile | None) -> list[ProviderName]:
    if document is not None and "discussion" in document.modes:
        return list(document.modes["discussion"])
    if document is not None and (document.clis or document.modes):
        seen: list[ProviderName] = list(document.clis)
        for entries in document.modes.values():
            seen.extend(provider for provider in entries if provider not in seen)
        return seen
    return list(cast(tuple[ProviderName, ...], get_args(ProviderName.__value__)))


def _autofill_meeting_seats(
    specs: list[GroupSeatSpec],
    used: Counter[str],
    *,
    count: int,
    root: Path,
) -> tuple[list[GroupSeatSpec], frozenset[str]]:
    unset = count - len(specs)
    try:
        document = read_members()
        permissions = read_permissions()
        health = provider_health.active(root)
    except (MemberFileError, PermissionFileError) as exc:
        raise ToolError(str(exc)) from exc

    def _installed(provider: str) -> bool:
        return get_adapter(provider).is_installed()

    usable: list[ProviderName] = []
    for provider in _discussion_candidates(document):
        _, _, _, _, reason = _discussion_choice_state(
            MeetingSeatChoice(provider=provider),
            {},
            document=document,
            permissions=permissions,
            excluded=runtime.EXCLUDED_PROVIDERS,
            installed=_installed,
            health=health,
        )
        if reason is None:
            usable.append(provider)
    if not usable:
        raise ToolError(
            f"members was omitted and {unset} of the App's {count} meeting seats are "
            "unset, but no usable discussion member is available; pass members."
        )
    try:
        resolved = [
            chosen
            for chosen, _, _, _ in _select_meeting_seats(
                specs, document=document, permissions=permissions, root=root
            )
        ]
        remaining_slots, _limits = account_limits.bucket_remaining_slots(
            [
                *((choice.provider, choice.account) for choice in resolved),
                *((provider, None) for provider in usable),
            ]
        )
    except SettingsFileError as exc:
        raise ToolError(str(exc)) from exc
    effective_used: Counter[str] = Counter()
    for choice in resolved:
        effective_used[choice.provider] += 1
        try:
            bucket = (choice.provider, accounts.concurrency_bucket(choice.provider, choice.account))
        except (OSError, ValueError):
            continue
        if (rem := remaining_slots.get(bucket)) is not None and rem > 0:
            remaining_slots[bucket] = rem - 1
    autofilled: set[str] = set()
    for _ in range(unset):
        pick: tuple[ProviderName, tuple[str, str]] | None = None
        best_rank: tuple[int, int] | None = None
        for idx, provider in enumerate(usable):
            try:
                bucket = (provider, accounts.concurrency_bucket(provider, None))
            except (OSError, ValueError):
                continue
            rem = remaining_slots.get(bucket)
            if rem is not None and rem <= 0:
                continue
            rank = (effective_used[provider], idx)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                pick = (provider, bucket)
        if pick is None:
            raise ToolError(
                f"members was omitted and {unset} of the App's {count} meeting seats are "
                "unset, but no discussion member has remaining concurrency capacity; pass members."
            )
        provider, bucket = pick
        if (rem := remaining_slots.get(bucket)) is not None:
            remaining_slots[bucket] = rem - 1
        effective_used[provider] += 1
        used[provider] += 1
        number = used[provider]
        seat_id = provider if number == 1 else f"{provider}-{number}"
        autofilled.add(seat_id)
        specs.append(GroupSeatSpec(id=seat_id, provider=provider))
    return specs, frozenset(autofilled)


def _app_members(host: Host, root: Path) -> tuple[list[GroupSeatSpec], frozenset[str]]:
    """The App's meeting seats as seat specs; unset slots auto-fill from usable discussion members."""
    try:
        meeting = app_meeting(host)
        saved = accounts.read_accounts()
    except (MemberFileError, accounts.AccountsFileError) as exc:
        raise ToolError(str(exc)) from exc
    if meeting is None:
        raise ToolError(_NO_APP_MEETING)
    registered = accounts.ids_by_provider(saved.accounts if saved is not None else ())
    configured = [
        seat for seat in meeting.seats if seat is not None and meeting_seat_set(seat, registered)
    ][: meeting.count]
    used: Counter[str] = Counter()
    specs: list[GroupSeatSpec] = []
    for seat in configured:
        used[seat.provider] += 1
        number = used[seat.provider]
        specs.append(
            GroupSeatSpec(
                id=seat.provider if number == 1 else f"{seat.provider}-{number}",
                provider=seat.provider,
                account=seat.account,
                fallbacks=list(seat.fallbacks),
            )
        )
    if meeting.count - len(specs) <= 0:
        return specs, frozenset()
    return _autofill_meeting_seats(specs, used, count=meeting.count, root=root)


def _open_show(
    conversations: Conversations,
    title: str,
    members: list[GroupSeatSpec],
    cwd: str | None,
    review: bool,
    isolated: bool,
    manager_session_id: str | None,
    dispatch_seats: list[str] | None = None,
    *,
    app_members: bool = False,
    autofilled_seats: frozenset[str] = frozenset(),
) -> tuple[str, list[GroupSeatPayload]]:
    if isolated:
        _check_isolated_options(members)
    document = read_members()
    permissions = read_permissions()
    chosen_seats = _select_meeting_seats(
        members,
        document=document,
        permissions=permissions,
        root=conversations.root,
    )
    prepared: list[GroupSeat] = []
    defaults: dict[str, list[str]] = {}
    receipts: dict[str, SeatFallback] = {}
    for seat, (chosen, chosen_options, chosen_applied, receipt) in zip(
        members, chosen_seats, strict=True
    ):
        accounts.resolve(chosen.provider, chosen.account)
        if chosen_options or chosen_applied:
            options, defaults[seat.id] = chosen_options, chosen_applied
        else:
            options, defaults[seat.id] = apply_member(
                document,
                "discussion",
                chosen.provider,
                seat.provider_options,
                runtime.EXCLUDED_PROVIDERS,
                permissions=permissions,
            )
        if receipt is not None:
            receipts[seat.id] = receipt
        prepared.append(
            GroupSeat(
                seat.id,
                chosen.provider,
                options,
                Path(seat.cwd if seat.cwd is not None else cwd or "."),
                seat.role,
                seat.access,
                chosen.account,
                accounts.label_of(chosen.account),
            )
        )
    if dispatch_seats:
        provider_health.check(
            conversations.root,
            (
                (seat.provider, seat.account, provider_health.model_option(seat.provider_options))
                for seat in prepared
                if seat.id in dispatch_seats
            ),
        )
    state = conversations.open_show(
        title,
        Path(cwd) if cwd is not None else None,
        prepared,
        review=review,
        isolated=isolated,
        manager_session_id=manager_session_id,
    ).state
    opened: list[GroupSeatPayload] = []
    for seat in state.seats:
        seat_cwd = Path(seat.cwd)
        provider_instructions_applied = False
        if seat_cwd.is_absolute() and seat_cwd.is_dir():
            probe_req = InvocationRequest(
                provider=seat.provider,
                prompt="-",
                cwd=seat_cwd,
                provider_options=seat.provider_options,
                read_only=seat.access == "read",
                account=seat.account,
            )
            provider_instructions_applied = bool(
                get_adapter(seat.provider).extra_task_instructions(probe_req)
            )
        item: GroupSeatPayload = {
            "id": seat.id,
            "identity": seat_identity(state, seat.id, current=True),
            "provider": seat.provider,
            "cwd": seat.cwd,
            "model": str(seat.provider_options["model"])
            if "model" in seat.provider_options
            else None,
            "effort": str(seat.provider_options["effort"])
            if "effort" in seat.provider_options
            else None,
            "role": seat.role,
            "access": seat.access,
            "defaults_applied": [
                *([APP_MEETING_APPLIED] if app_members else []),
                *([APP_MEETING_AUTOFILL_APPLIED] if seat.id in autofilled_seats else []),
                *defaults[seat.id],
                *([READ_ONLY_APPLIED] if seat.access == "read" else []),
                *([PROVIDER_TASK_INSTRUCTIONS_APPLIED] if provider_instructions_applied else []),
            ],
        }
        if seat.account is not None:
            item["account"] = seat.account
        if (receipt := receipts.get(seat.id)) is not None:
            item["seat_fallback"] = receipt
        opened.append(item)
    return state.id, opened


def _reject_bot_room(conversations: Conversations, group_id: str) -> None:
    record = conversations.records.get(group_id) or conversations.load(group_id)
    if record is not None and record.state.host == BOT_ROOM_HOST:
        raise ToolError(
            "This conversation is a Bot room managed by the AgentNave App and cannot be "
            "controlled via meeting tools."
        )


async def run_round(
    prompt: Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=12000,
            description=(
                "Shared task; no seats posts a public remark without starting a round; omit only to create."
            ),
        ),
    ] = None,
    group_id: Annotated[
        str | None,
        Field(
            description="Meeting to continue; omit to open a new meeting from title and members."
        ),
    ] = None,
    seats: Annotated[
        list[str] | None,
        Field(
            description=(
                "Ordered seat ids to answer once; omitted or [] posts a remark, except that on "
                "creation with a prompt and no members every App seat answers."
            )
        ),
    ] = None,
    order: Annotated[
        Literal["parallel", "serial"],
        Field(
            description=(
                "parallel: answers hidden from peers this round; serial: later seats see earlier answers."
            )
        ),
    ] = "parallel",
    instructions: Annotated[
        dict[str, str] | None,
        Field(description="Optional private instruction per seat id; never sent to other seats."),
    ] = None,
    forward: Annotated[
        ForwardSpecs | None,
        Field(
            description=(
                "Up to 20 unique message_ids of succeeded tasks or committed entries in this "
                "workspace or a linked handover workspace, committed as data before this round; "
                "requires seats."
            )
        ),
    ] = None,
    title: Annotated[
        str | None,
        Field(
            description=(
                "New meeting title: at most 48 columns (CJK=2); the first also names this workspace."
            )
        ),
        AfterValidator(_short_title),
    ] = None,
    members: Annotated[
        list[GroupSeatSpec] | None,
        Field(
            min_length=2,
            max_length=7,
            description="New meeting only: its 2–7 seats; omit to use the App's meeting seats.",
        ),
    ] = None,
    cwd: Annotated[
        str | None,
        Field(
            description="New meeting only: absolute directory seats run in; ignored when isolated."
        ),
    ] = None,
    review: Annotated[
        bool,
        Field(description="New meeting only: hold each answer until decide_answers decides it."),
    ] = False,
    isolated: Annotated[
        bool,
        Field(
            description=(
                "New meeting only: each seat runs in its own empty directory, cwd is ignored, and "
                "seat options may only set model and effort (and Pi's or DeepSeek's provider); "
                "the App's permission tier and defaults apply as usual and no tool is "
                "disabled, so the prompt must say what seats may not do."
            )
        ),
    ] = False,
    retry_seats: Annotated[
        list[str] | None,
        Field(
            description=(
                "Failed/blocked seats to restart with the same input in a still-running parallel round; pass only with group_id. After it ends, use a new round."
            )
        ),
    ] = None,
    manager_model: ManagerModel = None,
    manager_session_id: ManagerSessionId = None,
    wait: Annotated[bool, Field(description=ROUND_WAIT)] = False,
    forward_mode: ForwardMode = "auto",
    checkpoint: bool = False,
    board_keys: Annotated[
        list[str] | None,
        Field(max_length=64, description="Optional confirmed workspace_board keys (or ['*'])."),
    ] = None,
    *,
    ctx: Context[Runtime],
) -> ShowRunPayload:
    """Create/continue a saved meeting; group_id equals conversation_id. Seats keep native
    sessions across rounds/restarts and automatically share committed entries.
    New: title required. Omit members to use the App's meeting seats and fallbacks; seat ids come
    from each seat's configured primary CLI in order (codex, claude, claude-2…), even when a
    fallback runs it. Unset App seats auto-fill from usable discussion members (refused only when
    the App has no meeting configured or no usable discussion member exists). On creation
    with a prompt, omitting both members and seats starts round 1 with every App seat; with
    explicit members or on an existing meeting, omitted seats posts a remark; explicit [] posts a
    remark; omit prompt to only create.
    Existing: omit creation-only arguments. One active round per meeting; wait on round_id.
    entries contains committed message_ids; unreceived flags ends/blockers/reviews for wait.
    At meeting close, post the summary you give the user as a prompt with no seats.
    """
    from agentnave.update_guard import UpdateGuardError, ensure_new_work_allowed

    conversations = _conversations(ctx)
    try:
        ensure_new_work_allowed(conversations.root, action="发起或继续会议")
    except UpdateGuardError as exc:
        raise ToolError(str(exc)) from exc
    if retry_seats is not None:
        extras = (
            prompt,
            seats,
            instructions,
            forward,
            title,
            members,
            cwd,
            review,
            isolated,
            checkpoint,
            board_keys,
            forward_mode != "auto",
        )
        if group_id is None or any(extras):
            raise ToolError("retry_seats takes only group_id. Correct the arguments and retry.")
        _reject_bot_room(conversations, group_id)
        payload, round_id = await _retry_seats(
            conversations, group_id, retry_seats, manager_session_id
        )
        ctx.request_context.lifespan_context.refresh_inbox()
        return await waited_dispatch(payload, round_id, wait, manager_session_id, ctx)
    new = group_id is None
    app_members = new and members is None and seats is None and prompt is not None
    autofilled_seats: frozenset[str] = frozenset()
    if app_members and title and title.strip():
        members, autofilled_seats = _app_members(conversations.host, conversations.root)
        seats = [seat.id for seat in members]
    seats = seats or []
    if new:
        if not title or not title.strip() or not members:
            raise ToolError(
                "A new meeting needs title and members (or a prompt with members and seats both omitted, "
                "to use the App's meeting seats). Correct the arguments and retry."
            )
        unknown = sorted(set(seats) - {seat.id for seat in members})
        if unknown:
            raise ToolError("Unknown seat ids: " + ", ".join(unknown) + ". Correct and retry.")
    elif title is not None or members is not None or cwd is not None or review or isolated:
        raise ToolError(
            "title, members, cwd, review and isolated only open a new meeting; omit them with "
            "group_id."
        )
    if checkpoint and (seats or prompt is None):
        raise ToolError("checkpoint is only for a host remark without seats.")
    if not seats and forward:
        raise ToolError("forward needs seats to answer this round. Correct and retry.")
    if not seats and wait:
        raise ToolError("wait needs seats to run a round. Correct the arguments and retry.")
    if prompt is None and (seats or not new):
        raise ToolError("prompt is required unless only opening a new meeting. Correct and retry.")
    if group_id is not None:
        _reject_bot_room(conversations, group_id)
    opened: list[GroupSeatPayload] | None = None
    if group_id is None:
        assert title is not None and members is not None
        try:
            group_id, opened = _open_show(
                conversations,
                title,
                members,
                cwd,
                review,
                isolated,
                manager_session_id,
                seats,
                app_members=app_members,
                autofilled_seats=autofilled_seats,
            )
        except (MemberFileError, PermissionFileError) as exc:
            raise ToolError(str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise ToolError(f"Invalid meeting: {exc}. Correct the arguments and retry.") from exc
    payload: ShowRunPayload = {"group_id": group_id}
    if opened is not None:
        payload["members"] = opened
    try:
        if prompt is None:
            return payload
        if not seats:
            conversations.post(
                group_id,
                prompt,
                checkpoint=checkpoint,
                manager_model=manager_model,
                manager_session_id=manager_session_id,
            )
            index = len(conversations.records[group_id].state.entries) - 1
            entry = conversations.records[group_id].state.entries[index]
            warnings = model_warnings(
                conversations.host,
                entry,
                conversations.records[group_id].state.manager_session,
                conversations.model_warned,
            )
            if warnings:
                payload["warnings"] = warnings
            payload["entries"] = [
                {
                    "message_id": entry_message_id(group_id, index),
                    "kind": "host",
                    "round": entry.round,
                }
            ]
            return payload
        # A serial round launches its first seat now and leases the others as it reaches them.
        board_block: str | None = None
        board_warnings: list[str] = []
        if board_keys:
            ws_id = conversations.inbox_key(manager_session_id)
            board_block, board_warnings = conversations.collab.mount_board(ws_id, board_keys)
        launching = seats if order == "parallel" else seats[:1]
        await conversations.claim_seats(group_id, launching)
        try:
            round_ = conversations.run(
                group_id,
                seats,
                order,
                prompt,
                instructions or {},
                manager_model=manager_model,
                manager_session_id=manager_session_id,
                forward=forward,
                forward_mode=forward_mode,
                board_context=board_block,
            )
        except BaseException:
            conversations.drop_seat_claims(group_id, launching)
            raise
    except KeyError as exc:
        raise ToolError("Unknown group_id; use list.") from exc
    except (OSError, ValueError) as exc:
        if new:
            raise ToolError(
                f"Meeting {group_id} was opened but nothing was posted: {exc}. Retry with group_id."
            ) from exc
        if isinstance(exc, (SettingsFileError, CapacityError)):
            raise ToolError(str(exc)) from exc
        raise _rejected(exc) from exc
    _add_started(payload, conversations, round_)
    if board_warnings:
        existing = payload.get("warnings")
        payload["warnings"] = [*existing, *board_warnings] if existing else list(board_warnings)
    return await waited_dispatch(payload, round_.id, wait, manager_session_id, ctx)


class ReviewReceipt(TypedDict):
    round_id: str
    decisions: dict[str, Decision]
    pending_review: list[str]
    committed: list[str]
    entries: list[CommittedEntryPayload]
    status: Literal["running", "review", "finished", "failed", "cancelled", "interrupted"]
    error: NotRequired[str]


async def decide_answers(
    round_id: Annotated[str, Field(min_length=1)],
    decisions: Annotated[
        dict[str, Decision],
        Field(min_length=1, description="seat_id -> publish or private"),
    ],
    *,
    ctx: Context[Runtime],
) -> ReviewReceipt:
    """Decide held answers atomically: publish shares with peers; private keeps between boss and
    seat. Repeating a decision is idempotent; changing it is rejected. Parallel rounds commit
    after all decisions; serial rounds then start the next seat. Returns after local commit
    when no work/review remains: finished needs no further call; running/review: follow your
    connection's wait mode from receipt next.
    """
    try:
        conversations = _conversations(ctx)
        target_group = conversations.round_conversation(round_id)
        if target_group is None:
            target_group = conversations.db.round_conversation(round_id)
        if target_group is not None:
            _reject_bot_room(conversations, target_group)
        saved = conversations.decide(round_id, decisions)
        try:
            live = conversations.round(round_id)
        except KeyError:
            live = None  # Restored history has no running driver.
        if (
            live is not None
            and not saved.pending_review()
            and all(run.status not in ("pending", "running") for run in live.runs)
        ):
            # Only local commits remain; never wait for a future serial seat here.
            assert live.task is not None
            await asyncio.shield(live.task)
            saved = next(
                item
                for item in conversations.record(live.group.id).state.rounds
                if item.id == round_id
            )
        group_id = live.group.id if live is not None else conversations.round_conversation(round_id)
        receipt: ReviewReceipt = {
            "round_id": round_id,
            "decisions": dict(decisions),
            "pending_review": [seat.seat_id for seat in saved.seats if seat.review == "pending"],
            "committed": [
                seat.seat_id for seat in saved.seats if seat.committed and seat.review != "private"
            ],
            "entries": _committed_payload(
                conversations.committed_entries(group_id, saved.number) if group_id else []
            ),
            "status": "review" if saved.pending_review() else saved.status,
        }
        if live is not None and live.finished:
            receipt["status"] = (
                "failed" if live.error else "cancelled" if live.cancelling else "finished"
            )
        error = live.error if live is not None else saved.error
        if error:
            receipt["error"] = error
        ctx.request_context.lifespan_context.refresh_inbox()
        return receipt
    except KeyError as exc:
        raise ToolError("Unknown round_id; read_conversation lists saved rounds.") from exc
    except (OSError, ValueError) as exc:
        raise _rejected(exc) from exc


_WORKSPACE_ID = r"^s-[0-9a-f]{32}$"


__all__ = [
    "_add_started",
    "_retry_seats",
    "_open_show",
    "run_round",
    "ReviewReceipt",
    "decide_answers",
    "_WORKSPACE_ID",
]
