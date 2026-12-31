"""Fit a boss's wait reply to the MCP text budget, with session-owned Markdown overflow."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from agentnave.host import tray_private_client
from agentnave.locks import locked_conversations
from agentnave.mcp_payloads import WaitPayload
from agentnave.mcp_projection import compact_json, without_empty_fields
from agentnave.transport.artifacts import MAX_WAIT_FILE_CONFLICTS
from agentnave.transport.attachments import result_path, write_result_attachment
from agentnave.transport.packer import Detail
from agentnave.transport.report_pages import PAGE_RESERVE, budget, cursor_next, deliver, report_page
from agentnave.transport.report_pages import WAIT_BYTES as WAIT_BYTES
from agentnave.transport.reports import REPORT_NOTICE, observed_facts, project_report
from agentnave.transport.sections import SectionLocation, index_message, wait_summary

if TYPE_CHECKING:
    from mcp.server.mcpserver.context import Context

    from agentnave.conversations import Conversations
    from agentnave.group import Round
    from agentnave.mcp_runtime import Runtime

_CURSOR = "0" * 32
_TERMINAL_FIELDS = (
    "model",
    "effort",
    "elapsed_ms",
    "defaults_applied",
    "progress_heads",
    "progress_age_ms",
    "output_age_ms",
)
_PREVIEW = "background_reply"
# Layer 1: items that require supervisor action or awareness before reading bodies.
_ACTION_REQUIRED = (
    "error",
    "prompts",
    "worker_asks",
    "follow_up",
    "warnings",
    "voided_queue",
    "queued_continuation",
)
# Layer 3: diagnostics, file lists, and progress, placed after bodies/attachments/conclusions.
_DIAGNOSTICS = (
    "facts",
    "usage",
    "file_conflicts_total",
    "file_conflicts",
    "task_changed_files",
    "changed_files_from_base",
    "nested_repos",
    "latest_milestone",
    "activity",
    "progress_heads",
    "progress_age_ms",
    "output_age_ms",
)


@dataclass(frozen=True)
class WaitDelivery:
    detail: Detail = "auto"
    max_chars: int | None = None


DEFAULT_WAIT_DELIVERY = WaitDelivery()


def _size(value: object) -> int:
    return len(compact_json(without_empty_fields(value)).encode("utf-8"))


def mark_round_outputs(payload: WaitPayload, rounds: list[Round]) -> None:
    """Claim each answer synchronously before the wait can yield to another collector."""
    for found, round_ in zip(payload["rounds"], rounds, strict=True):
        for seat, run in zip(found["seats"], round_.runs, strict=True):
            if seat.get("output") and run.result is not None:
                run.output_returned = True
        round_.release_delivered_outputs()


def _identity_only(row: dict[str, object]) -> None:
    if isinstance(identity := row.get("identity"), dict):
        row["identity"] = {"handle": cast(dict[str, object], identity).get("handle")}


def _terminal(row: dict[str, object]) -> None:
    _identity_only(row)
    for key in _TERMINAL_FIELDS:
        row.pop(key, None)


@dataclass
class _Body:
    row: dict[str, object]
    locator: dict[str, object]
    text: str
    reference: str | None
    path: Path | None
    reserved: bool = False

    @property
    def attachment(self) -> dict[str, object]:
        return {"attachment_path": str(self.path), "total_chars": len(self.text)}


# A field taken off its row before placement: row, locator, key, value.
_Field = tuple[dict[str, object], dict[str, object], str, object]


class _Receipt:
    def __init__(self, payload: WaitPayload, outer: dict[str, object] | None, limit: int) -> None:
        self.limit = limit
        self.payload = payload
        self.outer = outer
        self.envelope = payload if outer is None else outer
        self.overflow: list[dict[str, object]] = []
        self.spilled: set[int] = set()
        # Reserve the longest cursor used in the initial receipt before placing optional fields.
        payload.update(cursor=_CURSOR, cursor_lifetime="process")

    def place(self, row: dict[str, object], fields: dict[str, object]) -> bool:
        previous = {key: row[key] for key in fields if key in row}
        row.update(fields)
        if _size(self.envelope) <= self.limit:
            return True
        for key in fields:
            row.pop(key)
        row.update(previous)
        return False

    def deliver(
        self, row: dict[str, object], locator: dict[str, object], key: str, value: object
    ) -> None:
        if self.place(row, {key: value}):
            return
        if key in ("prompts", "worker_asks", "follow_up") and isinstance(value, list):
            kept: list[object] = []
            for item in cast(list[object], value):
                if self.place(row, {key: [*kept, item]}):
                    kept.append(item)
                else:
                    self.overflow.append(locator | {key: [item]})
            if kept:
                row[key] = kept
        else:
            self.overflow.append(locator | {key: value})

    def shown(self, row: dict[str, object]) -> bool:
        return id(row) not in self.spilled

    def spill_required(self, fields: list[_Field]) -> None:
        """An arbitrarily large selection can exceed the cap on identifiers alone.

        Runs after the optional fields are taken off and before they are placed. A row is kept
        together with its own fields while they fit, so the first page carries the questions and
        errors of the rows it shows; spilled rows carry theirs into the cursor.
        """
        if _size(self.envelope) <= self.limit:
            return
        payload = self.payload
        updates, rounds, pending = payload["updates"], payload["rounds"], payload["pending_ids"]
        scores = payload.pop("scores", None)
        payload.update(updates=[], rounds=[], pending_ids=[])
        if (outer := self.outer) is not None and _size(outer) > self.limit:
            keys = ("wait", "invocation_id", "conversation_id", "group_id", "status", "reason")
            excess = {key: outer.pop(key) for key in list(outer) if key not in keys}
            self.overflow.insert(0, {"dispatch": excess})
        # Keep as many complete rows as fit, and make every remaining row retrievable.
        previous, self.overflow = self.overflow, []
        row = cast(dict[str, object], payload)
        applied: list[_Field] = []
        # After the first row that no longer fits with its own fields, only rows that have none
        # are still shown, so the page does not fill up with bare rows.
        full = False
        groups: list[tuple[str, list[Any]]] = [
            ("updates", updates),
            ("rounds", rounds),
            ("pending_ids", pending),
        ]
        if scores:
            groups.append(("scores", scores))
        for key, items in groups:
            shown: list[object] = []
            for item in items:
                ids = _dict_ids(item)
                own = [field for field in fields if id(field[0]) in ids]
                if not (full and own):
                    for target, _, name, value in own:
                        target[name] = value
                    if self.place(row, {key: [*shown, item]}):
                        shown.append(item)
                        applied.extend(own)
                        continue
                    for target, _, name, _ in own:
                        target.pop(name)
                    full = full or bool(own)
                    if self.place(row, {key: [*shown, item]}):
                        shown.append(item)
                        continue
                self.overflow.append({key: [item]})
                self.spilled.update(ids)
        for target, _, name, _ in applied:
            target.pop(name)
        self.overflow.extend(previous)


def _dict_ids(value: object) -> set[int]:
    found: set[int] = set()
    if isinstance(value, dict):
        mapping = cast(dict[str, object], value)
        found.add(id(mapping))
        nested: list[object] = list(mapping.values())
    elif isinstance(value, list):
        nested = cast(list[object], value)
    else:
        return found
    for item in nested:
        found |= _dict_ids(item)
    return found


def _collect(
    payload: WaitPayload, root: Path
) -> tuple[list[tuple[dict[str, object], dict[str, object]]], list[_Body]]:
    rows: list[tuple[dict[str, object], dict[str, object]]] = [
        (cast(dict[str, object], payload), {})
    ]
    bodies: list[_Body] = []
    for update in payload["updates"]:
        row = cast(dict[str, object], update)
        invocation = update["invocation_id"]
        locator: dict[str, object] = {"invocation_id": invocation}
        rows.append((row, locator))
        if update["status"] != "running":
            if "facts" not in row and (facts := observed_facts(row)):
                row["facts"] = facts
            _terminal(row)
            if output := update.pop("output", None):
                ref = update.get("message_id")
                path = _message_path(root, ref) if ref else None
                bodies.append(_Body(row, locator, output, ref, path))
        if isolation := update.get("isolation"):
            rows.append((cast(dict[str, object], isolation), locator | {"field": "isolation"}))
    for round_ in payload["rounds"]:
        round_id = round_["round_id"]
        if round_["status"] != "running":
            _terminal(cast(dict[str, object], round_))
        rows.append((cast(dict[str, object], round_), {"round_id": round_id}))
        refs: dict[str | None, str] = {}
        for entry in round_["entries"]:
            _identity_only(cast(dict[str, object], entry))
            if entry["kind"] == "answer":
                refs[entry.get("seat")] = entry["message_id"]
        for seat in round_["seats"]:
            row = cast(dict[str, object], seat)
            locator = {"round_id": round_id, "seat_id": seat["seat_id"]}
            rows.append((row, locator))
            if seat["status"] in ("running", "pending"):
                continue
            _terminal(row)
            if output := seat.pop("output", None):
                ref = refs.get(seat["seat_id"])
                if ref:
                    path = _message_path(root, ref)
                else:
                    # An unpublished answer has no public history id. Its native run is immutable.
                    path = result_path(
                        root,
                        round_["group_id"],
                        f"r-{round_id}-{seat.get('invocation_id', seat['seat_id'])}",
                    )
                bodies.append(_Body(row, locator, output, ref, path))
    return rows, bodies


def _message_path(root: Path, reference: str) -> Path:
    conversation, kind, local = reference.split(":", 2)
    return result_path(root, conversation, f"{kind}-{local}")


def _take_fields(
    rows: list[tuple[dict[str, object], dict[str, object]]],
) -> tuple[list[_Field], list[_Field], list[_Field]]:
    action_fields: list[_Field] = [
        (row, locator, key, row.pop(key))
        for key in _ACTION_REQUIRED
        for row, locator in rows
        if key in row
    ]
    diagnostic_fields: list[_Field] = [
        (row, locator, key, row.pop(key))
        for key in _DIAGNOSTICS
        for row, locator in rows
        if key in row
    ]
    for row, locator in rows:
        if row.get("status") == "running" and "output" in row:
            diagnostic_fields.append((row, locator, "output", row.pop("output")))
    # Last and optional: a preview that does not fit is dropped, never paged (ADR-0114 §4).
    previews: list[_Field] = [
        (row, locator, _PREVIEW, row.pop(_PREVIEW)) for row, locator in rows if _PREVIEW in row
    ]
    return action_fields, diagnostic_fields, previews


def _cap_file_conflicts(payload: WaitPayload) -> None:
    """Keep file_conflicts as an array of at most 5 items plus total; never paged via cursor."""
    raw = payload.get("file_conflicts")
    if not raw:
        return
    existing_total = payload.get("file_conflicts_total")
    total = max(existing_total if isinstance(existing_total, int) else 0, len(raw))
    payload["file_conflicts_total"] = total
    if len(raw) > MAX_WAIT_FILE_CONFLICTS:
        payload["file_conflicts"] = raw[:MAX_WAIT_FILE_CONFLICTS]


def _place_file_conflicts(
    receipt: _Receipt, row: dict[str, object], key: str, value: object
) -> None:
    if not receipt.shown(row):
        return
    if key == "file_conflicts_total":
        receipt.place(row, {key: value})
        return
    if key == "file_conflicts" and isinstance(value, list):
        kept: list[object] = []
        for item in cast(list[object], value):
            if receipt.place(row, {key: [*kept, item]}):
                kept.append(item)
            else:
                break
        if kept:
            row[key] = kept


def _write(conversations: Conversations, path: Path, text: str) -> None:
    owner = path.parent.name
    record = conversations.records.get(owner)
    lock = (
        nullcontext()
        if record is not None and record.lock is not None
        else locked_conversations(conversations.root, [owner])
    )
    with lock:
        if conversations.db.revision(owner) is None:
            raise ValueError("Result conversation was removed")
        write_result_attachment(path, text)


def _attach(receipt: _Receipt, body: _Body, conversations: Conversations) -> bool:
    fields: dict[str, object] = body.attachment
    try:
        if body.path is None:
            raise ValueError("Result has no saved message id")
        _write(conversations, body.path, body.text)
    except (OSError, ValueError):
        if body.reserved:
            for key in fields:
                body.row.pop(key)
        if body.reference:
            fields = {
                "message_id": body.reference,
                "output_note": (
                    "Attachment unavailable. Use read_conversation with refs=[message_id] and "
                    "conversation_id (the part of message_id before the first colon)."
                ),
            }
        else:
            receipt.overflow.append(body.locator | {"output": body.text})
            fields = {
                "output_note": "Attachment unavailable. Read the answer with the wait cursor."
            }
    if not receipt.place(body.row, fields):
        receipt.overflow.append(body.locator | fields)
        return False
    return "attachment_path" in fields and receipt.shown(body.row)


def _attachment_toc(text: str) -> list[SectionLocation]:
    sections = index_message(text).sections
    if len(sections) < 2:
        return []
    return [
        {
            "section_id": section["section_id"],
            "heading": section["heading"],
            "line_start": section["line_start"],
            "line_end": section["line_end"],
        }
        for section in sections[:8]
    ]


def _place_bodies(
    receipt: _Receipt, bodies: list[_Body], conversations: Conversations, delivery: WaitDelivery
) -> None:
    # Reserve the path and length before choosing inline answers so they do not crowd out references.
    for body in bodies:
        if body.path is not None:
            body.reserved = receipt.place(body.row, body.attachment)
    remaining_chars = delivery.max_chars
    attached: list[_Body] = []
    for body in sorted(bodies, key=lambda item: len(compact_json(item.text).encode("utf-8"))):
        if body.reserved:
            for key in body.attachment:
                body.row.pop(key)
        if (
            receipt.shown(body.row)
            and delivery.detail in ("auto", "full")
            and (remaining_chars is None or len(body.text) <= remaining_chars)
            and receipt.place(body.row, {"output": body.text})
        ):
            if remaining_chars is not None:
                remaining_chars -= len(body.text)
            continue
        if body.reserved:
            body.row.update(body.attachment)
        attached.append(body)
    shown_attachments = [body for body in attached if _attach(receipt, body, conversations)]
    if delivery.detail != "outline":
        for body in shown_attachments:
            source, conclusion = wait_summary(body.text)
            if conclusion:
                fields: dict[str, object] = {"conclusion": conclusion}
                if source == "derived":
                    fields["summary_source"] = source
                receipt.place(body.row, fields)
    for body in shown_attachments:
        if toc := _attachment_toc(body.text):
            receipt.place(body.row, {"toc": toc})


def _fits_inline(envelope: object, bodies: list[_Body], delivery: WaitDelivery) -> bool:
    if bodies and (
        delivery.detail not in ("auto", "full")
        or (
            delivery.max_chars is not None
            and sum(len(body.text) for body in bodies) > delivery.max_chars
        )
    ):
        return False
    for body in bodies:
        body.row["output"] = body.text
    if _size(envelope) <= WAIT_BYTES:
        return True
    for body in bodies:
        body.row.pop("output")
    return False


def _overflow_items(items: list[dict[str, object]]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for number, item in enumerate(items, 1):
        if _size(item) <= WAIT_BYTES - 512:
            result.append(item)
            continue
        text = compact_json(item)
        for start in range(0, len(text), 1000):
            result.append(
                {
                    "item": number,
                    "part": start // 1000 + 1,
                    "json_fragment": text[start : start + 1000],
                }
            )
    return result


def _apply_score_top(item: Any, full_top: list[Any], count: int) -> None:
    total = len(full_top)
    if count > 0:
        item["top"] = full_top[:count]
        item["top_note"] = (
            f"Showing {count} of {total} top items to fit reply budget; "
            "read full results at results_path."
        )
    else:
        item.pop("top", None)
        item["top_note"] = (
            f"Omitted {total} top items to fit reply budget; read full results at results_path."
        )


def _trim_score_tops(payload: WaitPayload, outer: dict[str, object] | None) -> None:
    """Trim score top previews before spilling required wait lists so pending_ids/updates/rounds stay."""
    scores = payload.get("scores")
    if not scores:
        return
    envelope: object = payload if outer is None else outer
    if _size(envelope) <= WAIT_BYTES:
        return
    for item in scores:
        top = item.get("top")
        if not top:
            continue
        full_top = list(top)
        total = len(full_top)
        _apply_score_top(item, full_top, 0)
        if _size(envelope) > WAIT_BYTES:
            continue
        low, high = 0, total - 1
        while low < high:
            mid = (low + high + 1) // 2
            _apply_score_top(item, full_top, mid)
            if _size(envelope) <= WAIT_BYTES:
                low = mid
            else:
                high = mid - 1
        _apply_score_top(item, full_top, low)
        if _size(envelope) <= WAIT_BYTES:
            return


def budget_wait(
    payload: WaitPayload,
    delivery: WaitDelivery,
    manager_session_id: str | None,
    ctx: Context[Runtime],
    *,
    outer: dict[str, object] | None = None,
) -> None:
    runtime = ctx.request_context.lifespan_context
    conversations = runtime.conversations
    # The App's internal Bot import client reads attachment_path and transport_items.
    if tray_private_client() or not payload["updates"] or delivery.detail in ("card", "outline"):
        _budget_details(payload, delivery, manager_session_id, ctx, outer=outer)
        return
    _cap_file_conflicts(payload)
    payload["notice"] = REPORT_NOTICE
    for update in payload["updates"]:
        if delivery.detail == "auto":
            project_report(cast(dict[str, Any], update), conversations)
        elif update["status"] != "running":
            _terminal(cast(dict[str, object], update))
    envelope = payload if outer is None else outer
    chars = delivery.max_chars
    if (
        not payload["rounds"]
        and _size(envelope) <= budget(conversations)
        and (chars is None or sum(len(u.get("output", "")) for u in payload["updates"]) <= chars)
    ):
        conversations.file_conflict_dedup.finish_delivery(
            id(payload), delivered="file_conflicts_total" in payload
        )
        return
    reports = [u for u in payload["updates"] if u["status"] != "running" and u.get("output")]
    payload["updates"] = [
        u for u in payload["updates"] if u["status"] == "running" or not u.get("output")
    ]
    if not reports:
        _budget_details(payload, delivery, manager_session_id, ctx, outer=outer)
        return
    for report in reports:
        if (
            delivery.detail == "full"
            and _size({k: v for k, v in report.items() if k != "output"}) > PAGE_RESERVE
        ):
            project_report(cast(dict[str, Any], report), conversations)
        if any(key in report for key in _ACTION_REQUIRED):
            alert = report.copy()
            alert.pop("output", None)
            payload["updates"].append(alert)
            for key in _ACTION_REQUIRED:
                cast(dict[str, object], report).pop(key, None)
    # Keep actions and meeting results on the normal metadata transport.
    if payload["rounds"] or _size(envelope) > budget(conversations) - PAGE_RESERVE:
        _budget_details(
            payload, delivery, manager_session_id, ctx, outer=outer, reserve=PAGE_RESERVE
        )
    else:
        conversations.file_conflict_dedup.finish_delivery(
            id(payload), delivered="file_conflicts_total" in payload
        )
    deliver(payload, reports, runtime, manager_session_id, chars, outer)


def _budget_details(
    payload: WaitPayload,
    delivery: WaitDelivery,
    manager_session_id: str | None,
    ctx: Context[Runtime],
    *,
    outer: dict[str, object] | None = None,
    reserve: int = 0,
) -> None:
    runtime = ctx.request_context.lifespan_context
    conversations = runtime.conversations
    dedup = getattr(conversations, "file_conflict_dedup", None)
    _cap_file_conflicts(payload)
    rows, bodies = _collect(payload, conversations.root)
    if not reserve and _fits_inline(payload if outer is None else outer, bodies, delivery):
        if dedup is not None:
            dedup.finish_delivery(
                id(payload),
                delivered="file_conflicts" in payload or "file_conflicts_total" in payload,
            )
        return
    receipt = _Receipt(payload, outer, WAIT_BYTES - reserve)
    action_fields, diagnostic_fields, previews = _take_fields(rows)
    _trim_score_tops(payload, outer)
    # Reserve each kept row's action items and attachment reference only; Layer 3 diagnostics
    # must never push rows or attachment references off page 1.
    references: list[_Field] = [
        (body.row, body.locator, key, value)
        for body in bodies
        if body.path is not None
        for key, value in body.attachment.items()
    ]
    receipt.spill_required([*action_fields, *references])
    for row, locator, key, value in action_fields:
        receipt.deliver(row, locator, key, value)
    _place_bodies(receipt, bodies, conversations, delivery)
    for row, locator, key, value in diagnostic_fields:
        if key in ("file_conflicts", "file_conflicts_total"):
            _place_file_conflicts(receipt, row, key, value)
        else:
            receipt.deliver(row, locator, key, value)
    for row, _, key, value in previews:
        if receipt.shown(row):
            receipt.place(row, {key: value})
    if dedup is not None:
        dedup.finish_delivery(
            id(payload),
            delivered="file_conflicts" in payload or "file_conflicts_total" in payload,
        )
    if receipt.overflow:
        owner = _owner(conversations, manager_session_id)
        items = _overflow_items(receipt.overflow)
        if reserve:
            # Keep the host's original continuation after the last metadata page.
            items.append(
                {"resume_wait": payload["all_finished"], "next": receipt.envelope.get("next")}
            )
        payload["cursor"] = runtime.transport_snapshots.put(owner, items, pending=True)
    else:
        payload.pop("cursor")
        payload.pop("cursor_lifetime")


def _owner(conversations: Conversations, manager_session_id: str | None) -> str:
    return f"wait:{conversations.boss_key_of(manager_session_id) or ''}"


def wait_page(
    ctx: Context[Runtime], manager_session_id: str | None, cursor: str, seq: int | None
) -> WaitPayload:
    if (
        manager_session_id is not None
        and not ctx.request_context.lifespan_context.conversations.boss_key_of(manager_session_id)
    ):
        raise ValueError("Invalid manager_session_id")
    if cursor.startswith("r:"):
        return report_page(ctx.request_context.lifespan_context, manager_session_id, cursor, seq)
    page: WaitPayload = {
        "reason": "ready",
        "pending_ids": [],
        "all_finished": False,
        "updates": [],
        "rounds": [],
        "cursor": f"{_CURSOR}.{'0' * 12}",
        "cursor_lifetime": "process",
        "next": cursor_next(f"{_CURSOR}.{'0' * 12}", manager_session_id),
    }
    if seq is not None:
        page["seq"] = seq

    def fits(items: list[dict[str, object]]) -> bool:
        page["transport_items"] = items
        return _size(page) <= WAIT_BYTES

    runtime = ctx.request_context.lifespan_context
    owner = _owner(runtime.conversations, manager_session_id)
    items, following = runtime.transport_snapshots.page(owner, cursor, fits=fits)
    page["transport_items"] = items
    if following:
        page["cursor"] = following
        page["next"] = cursor_next(following, manager_session_id)
    else:
        runtime.transport_snapshots.received(cursor)
        page.pop("cursor")
        page.pop("cursor_lifetime")
        page.pop("next")
        if items and "resume_wait" in items[-1]:
            footer = items[-1]
            page["transport_items"] = items[:-1]
            page["all_finished"] = bool(footer["resume_wait"])
            if isinstance(after := footer.get("next"), str):
                page["next"] = after
    return page
