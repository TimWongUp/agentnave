"""Saved tray projections and manager-readable history."""

from __future__ import annotations

from datetime import datetime, timedelta

from agentnave.member_names import seat_identity, task_identity
from agentnave.naming import MemberName
from agentnave.naming import thread as _thread
from agentnave.store import Conversation, EntryRecord, RoundRecord, interrupted_reason
from agentnave.transport.preview import slim_director
from agentnave.transport.round_bodies import published_positions

_ABSENT = {
    "failed": "failed",
    "blocked": "blocked",
    "cancelled": "cancelled",
    "interrupted": "interrupted",
}


def _speaker(entry: EntryRecord) -> str | None:
    if entry.kind == "forward":
        return "@forward"  # forwarded content is the manager's action, never a host remark
    if entry.kind in ("task", "host"):
        return "@host"
    return entry.seat


def _show(state: Conversation) -> dict[str, object]:
    seats = {seat.id: seat for seat in state.seats}
    rounds = {round_.number: round_ for round_ in state.rounds}

    def recipients(number: int, kind: str) -> list[dict[str, object]]:
        round_ = rounds.get(number)
        targets = (
            [
                (run.seat_id, run.reported_model)
                for run in round_.seats
                if run.status not in {"pending", "not_started"}
                and not (run.error or "").startswith(
                    ("launch_error:", "state_write_failed:", "state_update_failed:")
                )
            ]
            if kind == "task" and round_ is not None
            else [(seat.id, None) for seat in state.seats]
            if kind == "host"
            else []
        )
        recipients: list[dict[str, object]] = []
        for seat_id, reported in targets:
            if seat_id not in seats:
                continue
            identity = seat_identity(
                state, seat_id, reported=reported, number=number, current=kind == "host"
            )
            recipients.append(
                {
                    "seat": seat_id,
                    "provider": seats[seat_id].provider,
                    "model": identity["model"],
                    "identity": identity,
                }
            )
        return recipients

    def answered_by(entry: EntryRecord) -> dict[str, object]:
        """The seat run's invocation id (answer or absent), which its delegated children cite."""
        round_ = rounds.get(entry.round)
        if entry.kind not in ("answer", "absent") or round_ is None:
            return {}
        run = next((item for item in round_.seats if item.seat_id == entry.seat), None)
        return {"invocation_id": run.invocation_id} if run and run.invocation_id else {}

    return {
        "view": "director",
        "host": state.host,
        "id": state.id,
        "title": state.title,
        "mode": state.kind,
        "review": state.review,
        "isolated": state.isolated,
        "seats": [
            {
                "id": seat.id,
                "label": seat.id,
                "identity": seat_identity(state, seat.id, current=True),
                "model": str(seat.provider_options.get("model", "")),
                "effort": seat.provider_options.get("effort"),
                **({"fast": True} if seat.provider_options.get("fast") is True else {}),
                "provider": seat.provider,
                "role": seat.role,
                "access": seat.access,
                "cwd": seat.cwd,
                **({"bot": seat.bot} if seat.bot is not None else {}),
            }
            for seat in state.seats
        ],
        "messages": [
            {
                "message_id": f"{state.id}:e:{index}",
                "speaker": _speaker(entry),
                **_entry_identity(state, entry),
                "kind": entry.kind,
                "round": entry.round,
                "text": (
                    f"(No reply this round: {_ABSENT.get(entry.text or '', entry.text)})"
                    if entry.kind == "absent"
                    else entry.text
                ),
                "time": entry.time,
                "manager_host": entry.manager_host,
                "manager_model": entry.manager_model,
                "manager_reported_model": entry.manager_reported_model,
                "manager_reported_effort": entry.manager_reported_effort,
                "reported_model": entry.reported_model,
                **(
                    {"forward_id": entry.forward_id, "forward_source": entry.forward_source}
                    if entry.kind == "forward"
                    else {}
                ),
                **(
                    {"bot_offer": entry.bot_offer}
                    if entry.kind == "bot_offer" and entry.bot_offer is not None
                    else {}
                ),
                **(
                    {"recipients": recipients(entry.round, entry.kind)}
                    if entry.kind in ("task", "host")
                    else {}
                ),
                **answered_by(entry),
            }
            for index, entry in enumerate(state.entries)
        ],
    }


def _round(state: Conversation, round_: RoundRecord) -> dict[str, object]:
    return {
        "number": round_.number,
        "order": round_.order,
        "status": "review" if round_.pending_review() else round_.status,
        "error": round_.error,
        "seats": [
            {
                "seat_id": seat.seat_id,
                "identity": seat_identity(
                    state, seat.seat_id, reported=seat.reported_model, number=round_.number
                ),
                "status": seat.status,
                "instruction": seat.instruction,
                "output": None if seat.status == "running" or seat.skipped else seat.output,
                "review": seat.review,
                "error": seat.error,
                "reported_model": seat.reported_model,
                "finished": seat.finished,
                "prompts": seat.prompts,
                **({"skipped": True} if seat.skipped else {}),
                **({"invocation_id": seat.invocation_id} if seat.invocation_id else {}),
            }
            for seat in round_.seats
        ],
    }


def _director(state: Conversation, peers: list[MemberName] | None = None) -> dict[str, object]:
    common: dict[str, object] = {
        "created": state.created,
        "cwd": conversation_cwd(state),
    }
    if state.kind == "task":
        tasks = [
            task.model_dump(exclude={"session_id", "capture_incomplete", "isolation_facts"})
            | {
                "message_id": f"{state.id}:t:{task.id}",
                "thread": _thread(task.provider, task.session_id),
                "identity": task_identity(state, task, peers),
            }
            for task in state.tasks
        ]
        return {
            "view": "director",
            "id": state.id,
            "title": state.title,
            "mode": "task",
            "host": state.host,
            "seats": [],
            "messages": [],
            "tasks": tasks,
        } | common
    latest = state.rounds[-1] if state.rounds else None
    data = _show(state) | common
    round_times = {entry.round: entry.time for entry in state.entries if entry.kind == "task"}
    data["private_messages"] = [
        {
            "round": round_.number,
            "seat_id": seat.seat_id,
            "text": seat.output,
            "identity": seat_identity(
                state, seat.seat_id, reported=seat.reported_model, number=round_.number
            ),
            "reported_model": seat.reported_model,
            "time": seat.finished or round_times.get(round_.number, state.created),
            "message_id": None,  # answers kept private are never shared, so never forwarded
        }
        for round_ in state.rounds
        for seat in round_.seats
        if seat.review == "private" and seat.output is not None and not seat.skipped
    ]
    # Private instructions go to one seat only; the director view shows them to the boss.
    data["rounds"] = [
        {
            "number": round_.number,
            "seats": [
                {
                    "seat_id": run.seat_id,
                    "identity": seat_identity(
                        state, run.seat_id, reported=run.reported_model, number=round_.number
                    ),
                    **({"prompts": run.prompts} if run.prompts else {}),
                }
                for run in round_.seats
            ],
        }
        for round_ in state.rounds
    ]
    # A round's instructions come from the boss that opened it.
    openers = {entry.round: entry for entry in state.entries if entry.kind == "task"}
    data["instructions"] = [
        {
            "round": round_.number,
            "seat_id": seat.seat_id,
            "text": seat.instruction,
            "identity": seat_identity(state, seat.seat_id, number=round_.number, current=True),
            "time": round_times.get(round_.number, state.created),
            **_compact(
                {
                    "manager_host": getattr(openers.get(round_.number), "manager_host", None),
                    "manager_model": getattr(openers.get(round_.number), "manager_model", None),
                    "manager_reported_model": getattr(
                        openers.get(round_.number), "manager_reported_model", None
                    ),
                    "manager_reported_effort": getattr(
                        openers.get(round_.number), "manager_reported_effort", None
                    ),
                }
            ),
        }
        for round_ in state.rounds
        for seat in round_.seats
        if seat.instruction
    ]
    data.update(
        {
            "status": "idle" if latest is None else _round(state, latest)["status"],
            "speaking": [seat.seat_id for seat in latest.seats if seat.status == "running"]
            if latest
            else [],
            "round": _round(state, latest) if latest else None,
        }
    )
    return data


def conversation_cwd(state: Conversation) -> str | None:
    return state.tasks[-1].cwd if state.kind == "task" and state.tasks else state.cwd


def timeline(
    state: Conversation,
    *,
    since_round: int = 0,
    include_private: bool = False,
    include_pending: bool = True,
    limit: int | None = None,
    peers: list[MemberName] | None = None,
) -> dict[str, object]:
    """A conversation as the manager reads it back: final messages in order, like the App.

    Shows list committed entries plus answers awaiting review; include_private adds each
    seat's private instructions and the answers kept private. Tasks list prompt and reply.
    limit keeps only the most recent messages or tasks and counts the rest in omitted.
    """
    data: dict[str, object] = {
        "conversation_id": state.id,
        "title": state.title,
        "kind": state.kind,
        "status": _status(state),
        "created": state.created,
    }
    if state.kind == "task":
        tasks = [
            _compact(
                {
                    "message_id": f"{state.id}:t:{task.id}",
                    "identity": task_identity(state, task, peers),
                    "provider": task.provider,
                    "model": task.reported_model or task.model or None,
                    "role": task.role,
                    "access": task.access,
                    "bot": task.bot,
                    "cwd": task.cwd,
                    "isolation_id": task.isolation_id,
                    "isolation_path": task.isolation_path,
                    "isolation_branch": task.isolation_branch,
                    "prompt": task.prompt,
                    "status": task.status,
                    "output": task.output or None,
                    **({"capture_incomplete": True} if task.capture_incomplete else {}),
                    "error": task.error,
                    "interrupted_reason": interrupted_reason(task.status, task.error),
                    "session_id": task.session_id,
                    **(
                        {
                            key: value
                            for key, value in task.model_dump(
                                include={
                                    "swarm_role",
                                    "invocation_id",
                                    "parent_invocation_id",
                                    "root_invocation_id",
                                    "dispatched_by",
                                    "dispatched_by_invocation_id",
                                    "delegation_depth",
                                    "turn_index",
                                    "swarm_phase",
                                    "swarm_pending_asks",
                                }
                            ).items()
                            if value is not None
                        }
                        if task.swarm_role
                        else {}
                    ),
                    "time": task.time,
                }
            )
            for task in state.tasks
        ]
        data["tasks"] = _latest(data, tasks, limit)
        return data
    data["cwd"] = state.cwd
    data["review"] = state.review
    data["seats"] = [
        _compact(
            {
                "id": seat.id,
                "identity": seat_identity(state, seat.id, current=True),
                "provider": seat.provider,
                "model": seat.provider_options.get("model"),
                "role": seat.role,
                "access": seat.access,
                "bot": seat.bot,
            }
        )
        for seat in state.seats
    ]
    data["rounds"] = len(state.rounds)
    if state.rounds:
        latest = state.rounds[-1]
        data["latest_round"] = {
            "round_id": latest.id,
            "round": latest.number,
            "order": latest.order,
            "status": "review" if latest.pending_review() else latest.status,
        }
        if any(interrupted_reason(seat.status, seat.error) for seat in latest.seats):
            data["latest_round"] |= {"interrupted_reason": "host_closed"}
    messages = _timeline_messages(state, since_round, include_private, include_pending)

    data["messages"] = _latest(data, messages, limit)
    return data


def _timeline_messages(
    state: Conversation, since_round: int, include_private: bool, include_pending: bool
) -> list[dict[str, object]]:
    # Per round: private instructions, answers outside the entries, and the seat order.
    extra: dict[int, tuple[list[dict[str, object]], list[dict[str, object]], list[str]]] = {}
    for round_ in state.rounds:
        if round_.number < since_round:
            continue
        before, answers, order = extra.setdefault(round_.number, ([], [], []))
        for seat in round_.seats:
            order.append(seat.seat_id)
            if include_private and seat.instruction:
                before.append(
                    {
                        "round": round_.number,
                        "kind": "instruction",
                        "to": seat.seat_id,
                        "text": seat.instruction,
                        "identity": seat_identity(
                            state, seat.seat_id, number=round_.number, current=True
                        ),
                    }
                )
            if not seat.skipped and (
                (include_pending and seat.review == "pending")
                or (include_private and seat.review == "private")
            ):
                answers.append(
                    {
                        "round": round_.number,
                        "kind": f"{seat.review}_answer",
                        "seat": seat.seat_id,
                        "identity": seat_identity(
                            state, seat.seat_id, reported=seat.reported_model, number=round_.number
                        ),
                        "text": seat.output,
                        **({"capture_incomplete": True} if seat.capture_incomplete else {}),
                    }
                )
    messages: list[dict[str, object]] = []
    numbers = sorted({entry.round for entry in state.entries} | set(extra))
    for number in (n for n in numbers if n >= since_round):
        before, answers, order = extra.get(number, ([], [], []))
        # A round number holds forwards and the task, then the answers, then host remarks
        # posted after the round (round 0 holds those posted before the first round).
        head: list[dict[str, object]] = []
        tail: list[dict[str, object]] = []
        for index, entry in enumerate(state.entries):
            if entry.round != number:
                continue
            message = _message(state, index, entry)
            if entry.kind in ("answer", "absent"):
                answers.append(message)
            else:
                (tail if entry.kind == "host" else head).append(message)
        position = {seat_id: index for index, seat_id in enumerate(order)}
        answers.sort(key=lambda message: position.get(str(message.get("seat")), len(order)))
        messages.extend([*head, *before, *answers, *tail])
    return messages


def _latest(
    data: dict[str, object], items: list[dict[str, object]], limit: int | None
) -> list[dict[str, object]]:
    if limit is None or len(items) <= limit:
        return items
    data["omitted"] = len(items) - limit
    return items[-limit:]


def _message(state: Conversation, index: int, entry: EntryRecord) -> dict[str, object]:
    return _compact(
        {
            "message_id": f"{state.id}:e:{index}",
            "round": entry.round,
            "kind": entry.kind,
            "seat": entry.seat,
            **_entry_identity(state, entry),
            "text": entry.text,
            "forward_source": entry.forward_source,
            **({"checkpoint": True} if entry.checkpoint else {}),
            **({"capture_incomplete": True} if entry.capture_incomplete else {}),
        }
    )


def _entry_identity(state: Conversation, entry: EntryRecord) -> dict[str, object]:
    if entry.seat is None or entry.kind not in ("answer", "absent"):
        return {}
    return {
        "identity": seat_identity(
            state, entry.seat, reported=entry.reported_model, number=entry.round
        )
    }


def _compact(data: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in data.items() if value is not None}


def _status(state: Conversation) -> str:
    return (
        "review"
        if state.pending_review()
        else state.rounds[-1].status
        if state.rounds
        else "running"
        if any(task.status == "running" for task in state.tasks)
        else state.tasks[-1].status
        if state.tasks
        else "idle"
    )


def updated(state: Conversation) -> str:
    """When the conversation last saw activity: a message, a task start or a task end."""
    return updated_at(
        state.created,
        [entry.time for entry in state.entries],
        [(task.time, task.elapsed_ms) for task in state.tasks],
    )


def updated_at(created: str, entry_times: list[str], task_spans: list[tuple[str, int]]) -> str:
    """updated() from the saved times alone, for listings that do not load conversations."""
    times = [_time(created)] + [_time(time) for time in entry_times]
    times += [
        start + timedelta(milliseconds=elapsed)
        for time, elapsed in task_spans
        if (start := _time(time)) is not None
    ]
    known = [time for time in times if time is not None]
    return max(known).isoformat() if known else created


def _time(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def snapshot(state: Conversation, peers: list[MemberName] | None = None) -> dict[str, object]:
    """One conversation as the tray app reads it."""
    return {
        "version": 1,
        "summary": {
            "id": state.id,
            "title": state.title,
            "mode": state.kind,
            "host": state.host,
            "host_source": state.host_source,
            "manager_session": state.manager_session,
            "status": _status(state),
            "updated": updated(state),
        },
        "director": slim_director(_director(state, peers), published_positions(state.entries)),
    }
