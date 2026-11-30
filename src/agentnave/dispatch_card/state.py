"""What a dispatch card shows: its employees, projected from saved history and live runs.

Only records of the calling boss's workspace are read; anything else reads as not visible.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Literal, NotRequired, TypedDict

from mcp.server.mcpserver.context import Context
from pydantic import BaseModel, Field

from agentnave.dispatch_card import character
from agentnave.mcp_runtime import Runtime
from agentnave.member_names import seat_identity
from agentnave.members import read_card_avatar
from agentnave.naming import UNKNOWN_MODEL, cli_label
from agentnave.store import Conversation, EntryRecord, RoundRecord, SeatRunRecord, TaskRecord

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager

type CardStatus = Literal["queued", "running", "succeeded", "failed", "blocked", "cancelled"]

TITLE_LIMIT = 120
REPLY_LIMIT = 280
TOPIC_LIMIT = 400
MAX_TASKS = 32

_TERMINAL: frozenset[str] = frozenset({"succeeded", "failed", "blocked", "cancelled"})
_SAVED_STATUS: dict[str, CardStatus] = {
    "pending": "queued",
    "running": "running",
    "succeeded": "succeeded",
    "failed": "failed",
    "blocked": "blocked",
    "cancelled": "cancelled",
    "not_started": "cancelled",
    "interrupted": "failed",
}


class CardTaskRef(BaseModel):
    invocation_id: str = Field(min_length=1, max_length=100)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=100)


class CardMemberPayload(TypedDict):
    ref: str  # the invocation id of a task, the seat id of a meeting seat
    visible: bool
    provider: NotRequired[str]
    name: NotRequired[str]  # model · effort · CLI
    character: NotRequired[str]  # the built-in head drawn in character mode
    task: NotRequired[str]
    status: NotRequired[CardStatus]
    started: NotRequired[str]
    updated: NotRequired[str]
    reply: NotRequired[str]
    activity: NotRequired[str]  # the tool a running member uses while it has no output yet


class CardStatePayload(TypedDict):
    kind: Literal["work", "meeting"]
    avatar: NotRequired[Literal["logo", "character"]]  # settings.json card_avatar
    visible: bool
    done: bool  # every member ended: the card stops refreshing
    members: list[CardMemberPayload]
    title: NotRequired[str]
    round: NotRequired[int]
    topic: NotRequired[str]


# Text summaries


_MARKUP = re.compile(r"^\s*(?:#{1,6}\s+|[-*+>]\s+|\d+[.)]\s+)")
_INLINE = re.compile(r"(\*\*|__|`+)")


def _plain(line: str) -> str:
    return _INLINE.sub("", _MARKUP.sub("", line)).strip()


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def first_line(text: str | None, limit: int = TITLE_LIMIT) -> str | None:
    """The first line with words, without Markdown markers."""
    for line in (text or "").splitlines():
        plain = _plain(line)
        if plain and not plain.startswith("```"):
            return _clip(plain, limit)
    return None


def opening(text: str | None, limit: int = REPLY_LIMIT) -> str | None:
    """The start of a reply as one paragraph."""
    lines = [_plain(line) for line in (text or "").splitlines() if not line.startswith("```")]
    joined = " ".join(line for line in lines if line)
    return _clip(joined, limit) if joined else None


def latest_line(text: str | None, limit: int = REPLY_LIMIT) -> str | None:
    """The most recent line of running output."""
    for line in reversed((text or "").splitlines()):
        plain = _plain(line)
        if plain and not plain.startswith("```"):
            return _clip(plain, limit)
    return None


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _after(start: str, milliseconds: int) -> str | None:
    try:
        return _iso(datetime.fromisoformat(start) + timedelta(milliseconds=milliseconds))
    except ValueError:
        return None


def _ago(milliseconds: int) -> str:
    return _iso(datetime.now(UTC) - timedelta(milliseconds=milliseconds))


# Reading records


class _Reader:
    """One card read: the boss's workspaces and the live runs of this server."""

    def __init__(self, ctx: Context[Runtime], manager_session_id: str | None) -> None:
        runtime = ctx.request_context.lifespan_context
        self.conversations: Conversations = runtime.conversations
        self.manager: InvocationManager = runtime.manager
        self.workspaces = _workspaces(self.conversations, runtime, manager_session_id)
        self.live = {item.invocation_id: item for item in self.manager.list_invocations()}

    def conversation(self, conversation_id: str) -> Conversation | None:
        try:
            record = self.conversations.record(conversation_id)
            record.refresh()
        except (KeyError, OSError, ValueError):
            return None
        state = record.state
        return state if state.manager_session in self.workspaces else None

    def live_status(self, invocation_id: str | None, saved: CardStatus) -> CardStatus:
        listing = self.live.get(invocation_id or "")
        if listing is None or invocation_id is None or saved != "running":
            return saved
        if listing.status is not None:
            return _SAVED_STATUS.get(listing.status.value, "failed")
        if self.manager.pending_prompts(invocation_id):
            return "blocked"
        return (
            "queued" if listing.phase is not None and listing.phase.value == "preparing" else saved
        )

    def progress(self, invocation_id: str | None, member: CardMemberPayload) -> None:
        """Fill the latest output, or the tool in use, of a run this server still holds."""
        if invocation_id is None or invocation_id not in self.live:
            return
        output, age = self.manager.recent_output(invocation_id)
        if (line := latest_line(output)) is not None and age is not None:
            member["reply"] = line
            member["updated"] = _ago(age)
            return
        activity = self.manager.snapshot(invocation_id).last_activity
        if activity is not None and activity.tool_name:
            member["activity"] = activity.tool_name


def _workspaces(
    conversations: Conversations, runtime: Runtime, manager_session_id: str | None
) -> set[str | None]:
    """The boss named by the card; without one, this chat's own and those this connection
    dispatched for."""
    try:
        named = conversations.reading_workspace(manager_session_id)
    except ValueError:
        return set()
    if manager_session_id is not None:
        return {named}
    return {named, *runtime.card_workspaces}


def _who(provider: str, model: str | None, effort: object) -> CardMemberPayload:
    """Who a member is: provider, the name as model · effort · CLI, and its head."""
    short = (model or "").rsplit("/", 1)[-1] or UNKNOWN_MODEL
    parts = [short, str(effort) if effort else "", cli_label(provider)]
    return {
        "ref": "",
        "visible": True,
        "provider": provider,
        "name": " · ".join(part for part in parts if part),
        "character": character(provider, model),
    }


# Work cards


def _locate(reader: _Reader, ref: CardTaskRef) -> tuple[Conversation, TaskRecord] | None:
    found = reader.conversations.task_invocations.get(ref.invocation_id)
    conversation_id = found[0] if found is not None else ref.conversation_id
    if conversation_id is None or (
        found is not None and ref.conversation_id not in (None, found[0])
    ):
        return None
    state = reader.conversation(conversation_id)
    if state is None:
        return None
    for task in state.tasks:
        if (found is not None and task.id == found[1]) or task.invocation_id == ref.invocation_id:
            return state, task
    return None


def task_member(reader: _Reader, ref: CardTaskRef) -> CardMemberPayload:
    located = _locate(reader, ref)
    if located is None:
        return {"ref": ref.invocation_id, "visible": False}
    _state, task = located
    model = task.reported_model or reader.manager.reported_model(ref.invocation_id) or task.model
    member = _who(task.provider, model, task.effort)
    member["ref"] = ref.invocation_id
    member["status"] = reader.live_status(
        ref.invocation_id, _SAVED_STATUS.get(task.status, "failed")
    )
    member["started"] = task.time
    if title := first_line(task.prompt):
        member["task"] = title
    if task.status == "running":
        reader.progress(ref.invocation_id, member)
    else:
        if updated := _after(task.time, task.elapsed_ms):
            member["updated"] = updated
        if reply := opening(task.output) or opening(task.error):
            member["reply"] = reply
    return member


def work_state(reader: _Reader, tasks: list[CardTaskRef]) -> CardStatePayload:
    members = [task_member(reader, ref) for ref in tasks]
    return {
        "kind": "work",
        "visible": any(member["visible"] for member in members),
        "done": _all_ended(members),
        "members": members,
    }


def _all_ended(members: list[CardMemberPayload]) -> bool:
    return all(not member["visible"] or member.get("status") in _TERMINAL for member in members)


# Meeting cards


def _topic_entry(state: Conversation, number: int) -> EntryRecord | None:
    return next(
        (entry for entry in state.entries if entry.kind == "task" and entry.round == number), None
    )


def seat_member(
    reader: _Reader,
    state: Conversation,
    round_: RoundRecord,
    run: SeatRunRecord,
    invocation_id: str | None,
    started: str | None,
) -> CardMemberPayload:
    seat = next((item for item in state.seats if item.id == run.seat_id), None)
    identity = seat_identity(state, run.seat_id, reported=run.reported_model, number=round_.number)
    provider = seat.provider if seat is not None else identity["provider"]
    effort = seat.provider_options.get("effort") if seat is not None else None
    member = _who(provider, identity["model"], effort)
    member["ref"] = run.seat_id
    member["status"] = reader.live_status(invocation_id, _SAVED_STATUS.get(run.status, "failed"))
    if title := first_line(run.instruction) or (seat.role if seat is not None else None):
        member["task"] = title
    if started is not None:
        member["started"] = started
    if run.status == "running":
        reader.progress(invocation_id, member)
    else:
        if run.finished is not None:
            member["updated"] = run.finished
        if reply := opening(run.output) or opening(run.error):
            member["reply"] = reply
    return member


def meeting_state(reader: _Reader, meeting_id: str, number: int | None) -> CardStatePayload:
    state = reader.conversation(meeting_id)
    if state is None or state.kind != "show":
        return {"kind": "meeting", "visible": False, "done": True, "members": []}
    if number is None:
        round_ = state.rounds[-1] if state.rounds else None
    else:
        round_ = next((item for item in state.rounds if item.number == number), None)
    payload: CardStatePayload = {
        "kind": "meeting",
        "visible": True,
        "done": True,
        "members": [],
        "title": state.title,
    }
    if round_ is None:
        return payload
    topic = _topic_entry(state, round_.number)
    live = reader.conversations.live_seat_invocations(round_.id)
    started = topic.time if topic is not None else None
    members = [
        seat_member(reader, state, round_, run, live.get(run.seat_id), started)
        for run in round_.seats
    ]
    payload["round"] = round_.number
    if topic is not None and (text := opening(topic.text, TOPIC_LIMIT)):
        payload["topic"] = text
    payload["members"] = members
    payload["done"] = round_.status != "running" and _all_ended(members)
    return payload


async def dispatch_card_state(
    tasks: Annotated[
        list[CardTaskRef] | None,
        Field(
            max_length=MAX_TASKS,
            description="Work card: each started task's invocation_id and conversation_id.",
        ),
    ] = None,
    meeting_id: Annotated[
        str | None,
        Field(min_length=1, max_length=100, description="Meeting card: the group_id."),
    ] = None,
    round: Annotated[  # noqa: A002 - the wire name of the round number
        int | None, Field(ge=1, description="Meeting card: the round; omit for the latest.")
    ] = None,
    manager_session_id: Annotated[
        str | None,
        Field(min_length=1, max_length=200, description="The dispatching call's boss chat ID."),
    ] = None,
    *,
    ctx: Context[Runtime],
) -> CardStatePayload:
    """App-only: what the employees of one dispatch card are doing. Read-only."""
    reader = _Reader(ctx, manager_session_id)
    if meeting_id is not None:
        state = meeting_state(reader, meeting_id, round)
    else:
        state = work_state(reader, tasks or [])
    # Read on every refresh, so open cards follow a change in the App.
    state["avatar"] = "character" if read_card_avatar() == "character" else "logo"
    return state
