"""Page original text, keeping the normal wait response shape on every delivery."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from agentnave.mcp_payloads import InvocationPayload, TokenUsagePayload, WaitPayload
from agentnave.mcp_projection import compact_json, without_empty_fields
from agentnave.transport.read_api import reading_scope
from agentnave.transport.reports import REPORT_NOTICE, observed_facts, resume_fields
from agentnave.transport.sections import fingerprint

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.mcp_runtime import Runtime

# 2026-12-26, docs/testing/wait-receipts.md. Claude kept 50k chars, Codex ~40k
# bytes (before nested JSON escaping), agy dropped a 10,250-byte tool result.
WAIT_BYTES = 8000
_HOST_BYTES = {
    "claude": 36000,  # Only content reaches the model, whole up to 50,000 characters.
    "codex": 16000,  # exec may expose both content and structuredContent.
}
# Space for cursor, next and continuation metadata. Try unpaged replies first.
PAGE_RESERVE = 1024
_REF = re.compile(r"([0-9a-f]{32}):t:([0-9a-f]{32})@([0-9a-f]{8}):([0-9a-f-]{36})")
_CURSOR = re.compile(
    r"r:([0-9a-f]{32})\.([0-9]{1,9})\.([1-9][0-9]{0,9})\.([0-9]{1,10})~([0-9]{1,10})~([01])~([^~]{0,240})"
)
_FALLBACK = (
    'After restart, use read_conversation(scope="workspace",mode="index") to find message IDs, '
    "then fetch full text by refs."
)


def budget(conversations: Conversations) -> int:
    return _HOST_BYTES.get(conversations.host.name or "", WAIT_BYTES)


def size(value: object) -> int:
    return len(compact_json(without_empty_fields(value)).encode())


def _split(text: str, limit: int, chars: int | None, start: int) -> list[int]:
    result: list[int] = []
    while start < len(text):
        end = min(len(text), start + limit, start + (chars or limit))
        if size(text[start:end]) - 2 > limit:
            low, high = start + 1, end
            while low < high:
                mid = (low + high + 1) // 2
                if size(text[start:mid]) - 2 <= limit:
                    low = mid
                else:
                    high = mid - 1
            end = low
        if end < len(text):
            for sep in ("\n\n", "\n"):
                at = text.rfind(sep, start, end)
                if at >= start + (end - start) // 2:
                    end = at + len(sep)
                    break
        result.append(start)
        start = end
    return result


def _empty(done: bool) -> WaitPayload:
    return {
        "reason": "ready",
        "pending_ids": [],
        "all_finished": done,
        "updates": [],
        "rounds": [],
        "notice": REPORT_NOTICE,
    }


def _owner(conversations: Conversations, session: str | None) -> str:
    return "reports:" + (conversations.boss_key_of(session) or "")


@dataclass
class _Report:
    row: InvocationPayload
    ref: str
    starts: list[int] | range
    first: int

    def offset(self, number: int) -> int:
        if not self.first <= number < self.first + len(self.starts):
            raise ValueError("Invalid report part")
        return self.starts[number - self.first]

    @property
    def total(self) -> int:
        return self.first + len(self.starts) - 1

    def part(self, number: int) -> InvocationPayload:
        start = self.offset(number)
        if self.total == 1:
            return self.row
        end = self.offset(number + 1) if number < self.total else None
        return cast(
            InvocationPayload,
            {
                **self.row,
                "output": self.row.get("output", "")[start:end],
                "part": number,
                "parts": self.total,
            },
        )


def _prepare(
    row: InvocationPayload, cap: int, chars: int | None, *, start: int = 0, first: int = 1
) -> _Report:
    text = row.get("output", "")
    if start >= len(text) or (first == 1) != (start == 0) or first > start + 1:
        raise ValueError("Invalid report position")
    ref = f"{row.get('message_id', '')}@{fingerprint(text)[:8]}:{row['invocation_id']}"
    base = row.copy()
    base.pop("output", None)
    limit = cap - PAGE_RESERVE - size(_empty(False)) - max(512, size(base)) - 64
    if limit < 6 and ("facts" in base or "usage" in base):
        trimmed = row.copy()
        trimmed.pop("facts", None)
        trimmed.pop("usage", None)
        base = trimmed.copy()
        base.pop("output", None)
        limit = cap - PAGE_RESERVE - size(_empty(False)) - max(512, size(base)) - 64
        row = trimmed
    if limit < 6:
        raise ValueError("Report metadata exceeds the page budget")
    # Tiny explicit character limits need no allocation per character.
    starts: list[int] | range
    if chars and chars * 6 <= limit:
        starts = range(start, len(text), chars)
    else:
        starts = _split(text, limit, chars, start)
    return _Report(row, ref, starts, first)


@dataclass
class _Batch:
    reports: list[_Report]
    chars: int | None
    finished: bool
    after: str | None
    metadata: str | None

    def refs(self, index: int) -> str:
        if len(self.reports) - index > 2:
            return ""
        refs = [item.ref for item in self.reports[index:]]
        return ",".join(refs) if all(_REF.fullmatch(ref) for ref in refs) else ""


def cursor_next(cursor: str, session: str | None) -> str:
    return f'wait(cursor="{cursor}")' + (" (keep manager_session_id)" if session else "")


def _fill(
    page: WaitPayload,
    batch: _Batch,
    runtime: Runtime,
    session: str | None,
    *,
    token: str = "",
    index: int = 0,
    part: int = 1,
    outer: dict[str, object] | None = None,
) -> None:
    """Pack complete reports first. Only an oversized report spans multiple calls."""
    if index >= len(batch.reports):
        raise ValueError("Invalid report offset")
    target = cast(dict[str, Any], page) if outer is None else outer
    cap = budget(runtime.conversations)
    used = sum(
        len(seat.get("output", "")) for meeting in page["rounds"] for seat in meeting["seats"]
    )
    while index < len(batch.reports):
        report = batch.reports[index]
        piece = report.part(part)
        length = len(piece.get("output", ""))
        alert = next(
            (u for u in page["updates"] if u["invocation_id"] == piece["invocation_id"]), None
        )
        cost = size(piece) + 1 if alert is None else size({**alert, **piece}) - size(alert)
        if size(target) + cost > cap - PAGE_RESERVE or (
            batch.chars and used + length > batch.chars
        ):
            break
        if alert is None:
            page["updates"].append(piece)
        else:
            alert.update(piece)
        used += length
        if part < report.total:
            part += 1
            break
        index += 1
        part = 1
    if index == len(batch.reports):
        if token:
            runtime.transport_snapshots.received(token)
        if batch.metadata:
            page["cursor"] = batch.metadata
            page["cursor_lifetime"] = "process"
            target["next"] = cursor_next(batch.metadata, session)
            page["all_finished"] = False
        elif batch.after:
            target["next"] = batch.after
        return
    if not token:
        token = runtime.transport_snapshots.put(
            _owner(runtime.conversations, session), [{"batch": batch}], pending=True
        )
    refs = batch.refs(index)
    start = batch.reports[index].offset(part)
    complete = int(batch.finished and not batch.metadata and not batch.after)
    cursor = f"r:{token}.{index}.{part}.{start}~{batch.chars or 0}~{complete}~{refs}"
    page.update(cursor=cursor, remaining=len(batch.reports) - index, all_finished=False)
    target["next"] = cursor_next(cursor, session) + (" " + _FALLBACK if not refs else "")


def deliver(
    payload: WaitPayload,
    reports: list[InvocationPayload],
    runtime: Runtime,
    session: str | None,
    chars: int | None,
    outer: dict[str, object] | None,
) -> None:
    target = cast(dict[str, Any], payload) if outer is None else outer
    cap = budget(runtime.conversations)
    batch = _Batch(
        [_prepare(row, cap, chars) for row in reports],
        chars,
        payload["all_finished"],
        cast(str | None, target.pop("next", None)),
        payload.pop("cursor", None),
    )
    payload.pop("cursor_lifetime", None)
    _fill(payload, batch, runtime, session, outer=outer)


def _restore(runtime: Runtime, session: str | None, refs: str) -> list[InvocationPayload]:
    conversations = runtime.conversations
    scope = reading_scope(conversations, session)
    reports: list[InvocationPayload] = []
    for value in refs.split(","):
        ref = _REF.fullmatch(value)
        if not ref:
            raise ValueError("Invalid report reference")
        cid, tid, sha, handle = ref.groups()
        exists, owner = conversations.db.conversation_workspace(cid)
        if not exists or not (owner in scope or (owner is None and not scope)):
            raise ValueError("Unknown or inaccessible report")
        try:
            state, _ = conversations.db.load(cid)
        except FileNotFoundError as exc:
            raise ValueError("Unknown or inaccessible report") from exc
        task = next((t for t in state.tasks if t.id == tid and t.status != "running"), None)
        if not task or (task.invocation_id and task.invocation_id != handle):
            raise ValueError("Unknown or inaccessible report")
        if not fingerprint(task.output).startswith(sha):
            raise ValueError("Report version mismatch")
        row: InvocationPayload = {
            "invocation_id": handle,
            "status": cast(Any, task.status),
            "title": task.role or state.title,
            "message_id": value.split("@")[0],
            "elapsed_ms": task.elapsed_ms,
            "output": task.output,
        }
        row.update(cast(InvocationPayload, resume_fields(task)))
        if task.session_id:
            row["session_id"] = task.session_id
        if task.capture_incomplete:
            row["capture_incomplete"] = True
        if task.usage:
            row["usage"] = cast(TokenUsagePayload, dict(task.usage))
        if task.isolation_facts or task.usage:
            probe: dict[str, Any] = dict(row)
            if task.isolation_facts:
                probe["isolation"] = task.isolation_facts
            if facts := observed_facts(probe):
                row["facts"] = cast(Any, facts)
        reports.append(row)
    return reports


def report_page(runtime: Runtime, session: str | None, cursor: str, seq: int | None) -> WaitPayload:
    match = _CURSOR.fullmatch(cursor)
    if not match:
        raise ValueError("Invalid report cursor")
    token, offset, number, position, limit, complete, refs = match.groups()
    start = int(position)
    index, part, chars = int(offset), int(number), int(limit) or None
    snapshots = runtime.transport_snapshots
    conversations = runtime.conversations
    if snapshots.contains(token):
        items, _ = snapshots.page(_owner(conversations, session), token, fits=lambda _: True)
        batch = cast(_Batch, items[0]["batch"])
        if (
            index >= len(batch.reports)
            or batch.chars != chars
            or batch.refs(index) != refs
            or batch.reports[index].offset(part) != start
        ):
            raise ValueError("Invalid report cursor")
    else:
        if not refs:
            raise ValueError(_FALLBACK)
        rows = _restore(runtime, session, refs)
        # Restore from a character offset. Diagnostic fields and the available room can
        # differ after restart. Stateless replay must not pin another pending snapshot.
        reports = [
            _prepare(
                row,
                budget(conversations),
                chars,
                start=start if i == 0 else 0,
                first=part if i == 0 else 1,
            )
            for i, row in enumerate(rows)
        ]
        after = (
            None
            if complete == "1"
            else "Temporary pending or wait state has expired. Run wait(wait_seconds=0) to check "
            "the inbox and history before delivering."
        )
        batch = _Batch(reports, chars, complete == "1", after, None)
        index = 0
    page = _empty(batch.finished)
    if seq is not None:
        page["seq"] = seq
    _fill(page, batch, runtime, session, token=token, index=index, part=part)
    return page
