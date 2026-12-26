"""Page original text, keeping the normal wait response shape on every delivery."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from agentnave.mcp_payloads import InvocationPayload, WaitPayload
from agentnave.mcp_projection import compact_json, without_empty_fields
from agentnave.transport.read_api import reading_scope
from agentnave.transport.reports import REPORT_NOTICE
from agentnave.transport.sections import fingerprint

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.mcp_runtime import Runtime

# 2026-12-26, docs/testing/wait-receipts.md. Claude kept 50k chars, Codex ~40k
# bytes (before nested JSON escaping), agy dropped a 10,250-byte tool result.
WAIT_BYTES = 8000
_LARGE_BYTES = 16000  # Codex exec may expose both content and structuredContent.
# Space for cursor, next and continuation metadata. Try unpaged replies first.
PAGE_RESERVE = 1024
_REF = re.compile(r"([0-9a-f]{32}):t:([0-9a-f]{32})@([0-9a-f]{8}):([0-9a-f-]{36})")
_CURSOR = re.compile(
    r"r:([0-9a-f]{32})\.([0-9]{1,9})\.([1-9][0-9]{0,9})~([0-9]{1,10})~([^~]{0,240})"
)
_FALLBACK = (
    '重启后用 read_conversation(scope="workspace",mode="index") 找消息编号，再按 refs 取全文。'
)


def budget(conversations: Conversations) -> int:
    return _LARGE_BYTES if conversations.host.name in ("claude", "codex") else WAIT_BYTES


def size(value: object) -> int:
    return len(compact_json(without_empty_fields(value)).encode())


def _split(text: str, limit: int, chars: int | None) -> list[str]:
    result: list[str] = []
    start = 0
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
        result.append(text[start:end])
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
    chunks: list[str] | range

    def part(self, number: int) -> InvocationPayload:
        if number > len(self.chunks):
            raise ValueError("Invalid report part")
        if len(self.chunks) == 1:
            return self.row
        if isinstance(self.chunks, range):
            start = self.chunks[number - 1]
            text = self.row.get("output", "")[start : start + self.chunks.step]
        else:
            text = self.chunks[number - 1]
        return cast(
            InvocationPayload,
            {**self.row, "output": text, "part": number, "parts": len(self.chunks)},
        )


def _prepare(row: InvocationPayload, cap: int, chars: int | None) -> _Report:
    text = row.get("output", "")
    ref = f"{row.get('message_id', '')}@{fingerprint(text)[:8]}:{row['invocation_id']}"
    base = row.copy()
    base.pop("output", None)
    limit = cap - PAGE_RESERVE - size(_empty(False)) - size(base) - 64
    if limit < 6:
        raise ValueError("Report metadata exceeds the page budget")
    # A tiny explicit max_output_chars must not allocate one dictionary per character.
    if chars and chars * 6 <= limit:
        return _Report(row, ref, range(0, len(text), chars))
    return _Report(row, ref, _split(text, limit, chars))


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
    used = 0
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
        if part < len(report.chunks):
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
            target["next"] = f'wait(cursor="{batch.metadata}")'
            page["all_finished"] = False
        elif batch.after:
            target["next"] = batch.after
        return
    if not token:
        token = runtime.transport_snapshots.put(
            _owner(runtime.conversations, session), [{"batch": batch}], pending=True
        )
    refs = batch.refs(index)
    cursor = f"r:{token}.{index}.{part}~{batch.chars or 0}~{refs}"
    page.update(cursor=cursor, remaining=len(batch.reports) - index, all_finished=False)
    target["next"] = (
        f'wait(cursor="{cursor}")'
        + ("，沿用 manager_session_id" if session else "")
        + (" " + _FALLBACK if not refs else "")
    )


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
        state, _ = conversations.db.load(cid)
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
        if task.session_id:
            row["session_id"] = task.session_id
        if task.capture_incomplete:
            row["capture_incomplete"] = True
        reports.append(row)
    return reports


def report_page(runtime: Runtime, session: str | None, cursor: str, seq: int | None) -> WaitPayload:
    match = _CURSOR.fullmatch(cursor)
    if not match:
        raise ValueError("Invalid report cursor")
    token, offset, number, limit, refs = match.groups()
    index, part, chars = int(offset), int(number), int(limit) or None
    snapshots = runtime.transport_snapshots
    conversations = runtime.conversations
    if snapshots.contains(token):
        items, _ = snapshots.page(_owner(conversations, session), token, fits=lambda _: True)
        batch = cast(_Batch, items[0]["batch"])
        if batch.chars != chars or batch.refs(index) != refs:
            raise ValueError("Invalid report cursor")
    else:
        if not refs:
            raise ValueError(_FALLBACK)
        rows = _restore(runtime, session, refs)
        batch = _Batch(
            [_prepare(row, budget(conversations), chars) for row in rows], chars, True, None, None
        )
        token, index = "", 0
    page = _empty(batch.finished)
    if seq is not None:
        page["seq"] = seq
    _fill(page, batch, runtime, session, token=token, index=index, part=part)
    return page
