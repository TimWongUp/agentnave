"""Minimal stdlib-only worker client for AgentNave's controlled primitives (ADR-0143, ADR-0160).

Physically exposes only data primitives (ask, ask-status, milestone, note, fetch-ref, recall-memory) and
server-authorized operations for team leads (list-seats, recommend-seat, dispatch, status,
reply, answer-prompt, cancel). Imports zero orchestration, MCP, or management code.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ENV_ENDPOINT = "AGENTNAVE_WORKER_ENDPOINT"
ENV_AUTH = "AGENTNAVE_WORKER_AUTH"
ENV_DROPBOX = "AGENTNAVE_WORKER_DROPBOX"

# The transport envelope has its own filename. This id follows a logical operation
# even if the HTTP response is lost and the client switches to the file drop.
MUTATING_ACTIONS = frozenset(
    {"ask", "milestone", "note", "dispatch", "recommend-seat", "cancel", "reply", "answer-prompt"}
)


# The channel takes 32 KiB per request; the rest covers its envelope and request id.
MAX_REVIEW_REQUEST_BYTES = 30 * 1024
_REVIEW_TITLE_CHARS = 1000
_REVIEW_DESCRIPTION_HEAD = 1500
_REVIEW_DESCRIPTION_TAIL = 490
_NUMSTAT_LINE = re.compile(r"(\d+|-)\t(\d+|-)\t(\S.*)")


def _payload_bytes(payload: dict[str, object]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _fit_review(title: str, numstat: str, review: dict[str, object]) -> dict[str, object]:
    """A review-depth request within the channel's size. What is cut is said, so the service
    never waives a change it did not see in full; the minimum depth always goes along."""
    base: dict[str, object] = {"action": "recommend-seat", "access": "read", "isolation": False}
    payload = {**base, "prompt": title, "review": {**review, "numstat": numstat}}
    if _payload_bytes(payload) <= MAX_REVIEW_REQUEST_BYTES:
        return payload
    lines = [line.strip() for line in numstat.splitlines() if line.strip()]
    if not all(_NUMSTAT_LINE.fullmatch(line) for line in lines):
        # Checked here because cutting could hide a diff the service would refuse.
        raise ValueError("--numstat takes `git diff --numstat` lines only: added, deleted, path")
    short = {**review}
    clipped = len(title) > _REVIEW_TITLE_CHARS
    description = review.get("description")
    kept_chars = _REVIEW_DESCRIPTION_HEAD + _REVIEW_DESCRIPTION_TAIL
    if isinstance(description, str) and len(description) > kept_chars:
        head = description[:_REVIEW_DESCRIPTION_HEAD]
        short["description"] = f"{head}\n…\n{description[-_REVIEW_DESCRIPTION_TAIL:]}"
        clipped = True

    def fitted(kept: list[str], omitted: int, clipped: bool) -> dict[str, object]:
        return {
            **base,
            "prompt": title[:_REVIEW_TITLE_CHARS],
            "review": {
                **short,
                "numstat": "\n".join(kept),
                "omitted_files": omitted,
                "clipped": clipped,
            },
        }

    room = MAX_REVIEW_REQUEST_BYTES - _payload_bytes(fitted([], len(lines), clipped))
    kept: list[str] = []
    for line in lines:
        room -= len(json.dumps(line, ensure_ascii=False).encode("utf-8")) + 2
        if room < 0:
            break
        kept.append(line)
    if not kept and lines:  # one absurdly long path
        kept, clipped = [lines[0][:_REVIEW_TITLE_CHARS]], True
    return fitted(kept, len(lines) - len(kept), clipped)


def _send_http(
    endpoint: str, token: str, payload: dict[str, object], timeout: float
) -> dict[str, object]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _send_dropbox(
    dropbox: Path, token: str, payload: dict[str, object], timeout: float
) -> dict[str, object]:
    inbox = dropbox / "inbox"
    outbox = dropbox / "outbox"
    inbox.mkdir(parents=True, exist_ok=True)
    req_id = uuid.uuid4().hex
    envelope = {"token": token, "payload": payload}
    tmp = inbox / f".{req_id}.tmp"
    final = inbox / f"{req_id}.json"
    tmp.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    tmp.replace(final)
    reply_path = outbox / f"{req_id}.json"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if reply_path.is_file():
            raw = reply_path.read_text(encoding="utf-8")
            with contextlib.suppress(OSError):
                reply_path.unlink()
            return json.loads(raw)
        time.sleep(0.15)
    return {"ok": False, "code": "timeout", "error": "Timed out waiting for dropbox response"}


def call_channel(payload: dict[str, object], *, timeout: float = 310.0) -> dict[str, object]:
    endpoint = os.environ.get(ENV_ENDPOINT, "").strip()
    token = os.environ.get(ENV_AUTH, "").strip()
    dropbox_raw = os.environ.get(ENV_DROPBOX, "").strip()
    if not token:
        return {
            "ok": False,
            "code": "not_configured",
            "error": "Worker channel environment variables are not set",
        }
    action = payload.get("action")
    if isinstance(action, str) and action in MUTATING_ACTIONS:
        payload = {"request_id": uuid.uuid4().hex, **payload}
    if endpoint:
        try:
            return _send_http(endpoint, token, payload, timeout=timeout)
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode("utf-8"))
            except Exception:
                return {"ok": False, "code": f"http_{exc.code}", "error": str(exc)}
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            if not dropbox_raw:
                return {"ok": False, "code": "unreachable", "error": "Worker endpoint unreachable"}
    if dropbox_raw:
        return _send_dropbox(Path(dropbox_raw), token, payload, timeout=timeout)
    return {"ok": False, "code": "not_configured", "error": "No worker transport configured"}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agentnave.collab.worker_cli",
        description="Controlled worker channel. Group actions require a team lead turn.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("ask", help="Ask your parent a non-permission clarification question")
    ask.add_argument("question", help="Question text")
    ask.add_argument("--context", default=None, help="Optional brief context")
    ask.add_argument("--no-wait", action="store_true", help="Return immediately with ask_id")
    ask.add_argument("--timeout", type=float, default=300.0, help="Wait timeout in seconds")

    check = sub.add_parser("ask-status", help="Read a pending or answered ask from this turn")
    check.add_argument("ask_id", help="Id returned by ask, including after timeout or --no-wait")

    ms = sub.add_parser("milestone", help="Record a persistent progress milestone")
    ms.add_argument("--phase", required=True, help="Short phase label")
    ms.add_argument("--summary", required=True, help="Concise milestone summary")
    ms.add_argument("--commit-oid", default=None, help="Optional commit OID")
    ms.add_argument("--artifact", action="append", default=[], help="Optional artifact path/id")

    note = sub.add_parser("note", help="Record a short workspace-scoped peer_data note")
    note.add_argument("body", help="Short note text (<= 1024 UTF-8 bytes)")

    fetch = sub.add_parser("fetch-ref", help="Fetch an authorized workspace message reference")
    fetch.add_argument("ref", help="Authorized message_id or section/line reference")

    recall = sub.add_parser("recall-memory", help="Search memory bound to this invocation")
    recall.add_argument("--query", required=True, help="Search words; all words must match")
    recall.add_argument("--limit", type=int, help="Maximum number of facts to return")

    sub.add_parser(
        "list-seats",
        help="List ordinary seats, read-only review slots and specialists for team lead dispatch",
    )

    rec = sub.add_parser(
        "recommend-seat",
        help="Ask the decision model to pick a seat or specialist, or judge a review depth",
    )
    rec.add_argument(
        "prompt", help="Task brief for seat selection, or the change title with --numstat"
    )
    rec.add_argument("--access", choices=("read", "write"), required=True, help="Task access")
    rec.add_argument("--isolation", action="store_true", help="Whether task uses isolated dir")
    rec.add_argument("--bot", default=None, help="Explicit specialist id or unique name")

    rec.add_argument(
        "--numstat",
        default=None,
        help="Judge only the review depth: `git diff --numstat` output, or '-' to read stdin",
    )
    rec.add_argument("--description", default=None, help="Change description, with --numstat")
    rec.add_argument(
        "--minimum",
        choices=("quick", "standard", "deep"),
        default=None,
        help="Lowest review depth the project allows, with --numstat",
    )

    disp = sub.add_parser(
        "dispatch",
        help="Dispatch a depth-2 worker, reviewer or specialist in this team lead's group",
    )
    disp.add_argument("prompt", help="Self-contained worker brief")
    disp.add_argument("--role", help="Short work title, not a model name. Required with --seat")
    disp.add_argument("--access", choices=("read", "write"), required=True, help="Worker access")
    disp.add_argument(
        "--seat",
        default=None,
        help="Seat id from list-seats, explicit review slot (read only), or 'auto' for ordinary work",
    )
    disp.add_argument("--bot", default=None, help="Specialist id or unique name from list-seats")
    disp.add_argument("--session-id", default=None, help="Resume a worker session from this group")
    disp.add_argument(
        "--implementer",
        action="append",
        default=[],
        help="Review slot only: a model or task id that wrote the change; repeat for more. "
        "This group's writing workers count by themselves",
    )
    disp.add_argument("--isolation", action="store_true", help="Request isolated git worktree")

    st = sub.add_parser("status", help="Inspect children of this team lead's group")
    st.add_argument("--invocation", default=None, help="Inspect one child invocation_id in detail")

    st.add_argument(
        "--offset", type=int, help="Start character for one child's output (zero-based)"
    )
    st.add_argument("--limit", type=int, help="Characters to read from one child (1-16000)")

    rep = sub.add_parser("reply", help="Answer a pending ask from a child in this group")
    rep.add_argument("--invocation", required=True, help="Child invocation_id")
    rep.add_argument("--ask-id", required=True, help="Pending ask_id")
    rep.add_argument("message", help="Reply text")

    ans = sub.add_parser(
        "answer-prompt", help="Answer a pending native CLI prompt for a child in this group"
    )
    ans.add_argument("--invocation", required=True, help="Child invocation_id")
    ans.add_argument("--prompt-id", required=True, help="Pending prompt_id")
    ans.add_argument(
        "--decision", choices=("deny",), help="Only the supervisor can approve permissions"
    )
    ans.add_argument("--reason", default=None, help="Optional short reason")
    ans.add_argument("--answers-json", default=None, help="JSON object for multi-question answers")

    can = sub.add_parser("cancel", help="Cancel a running or queued child in this group")
    can.add_argument("--invocation", required=True, help="Child invocation_id")

    return parser


def _payload_for_args(args: argparse.Namespace) -> tuple[dict[str, object], float]:
    cmd = args.command
    if cmd == "ask":
        payload: dict[str, object] = {
            "action": "ask",
            "question": args.question,
            "wait_reply": not args.no_wait,
            "timeout_seconds": args.timeout,
        }
        if args.context:
            payload["context"] = args.context
        return payload, max(10.0, args.timeout + 10.0)
    if cmd == "ask-status":
        return {"action": "ask-status", "ask_id": args.ask_id}, 30.0
    if cmd == "milestone":
        payload = {"action": "milestone", "phase": args.phase, "summary": args.summary}
        if args.commit_oid:
            payload["commit_oid"] = args.commit_oid
        if args.artifact:
            payload["artifacts"] = list(args.artifact)
        return payload, 30.0
    if cmd == "note":
        return {"action": "note", "body": args.body}, 30.0
    if cmd == "fetch-ref":
        return {"action": "fetch-ref", "ref": args.ref}, 30.0
    if cmd == "recall-memory":
        payload = {"action": "recall-memory", "query": args.query}
        if args.limit is not None:
            payload["limit"] = args.limit
        return payload, 30.0
    if cmd == "list-seats":
        return {"action": "list-seats"}, 30.0
    if cmd == "recommend-seat":
        payload = {
            "action": "recommend-seat",
            "prompt": args.prompt,
            "access": args.access,
            "isolation": bool(args.isolation),
        }
        if args.bot is not None:
            payload["bot"] = args.bot
        if args.numstat is not None:
            if args.isolation or args.bot is not None or args.access != "read":
                raise ValueError("--numstat takes --access read, and no --bot or --isolation")
            numstat = args.numstat
            if numstat == "-":  # paths are UTF-8 whatever the console's code page
                numstat = sys.stdin.buffer.read().decode("utf-8", errors="replace")
            review: dict[str, object] = {}
            if args.description is not None:
                review["description"] = args.description
            if args.minimum is not None:
                review["minimum"] = args.minimum
            return _fit_review(args.prompt, numstat, review), 60.0
        elif args.description is not None or args.minimum is not None:
            raise ValueError("--description and --minimum need --numstat")
        return payload, 60.0
    if cmd == "dispatch":
        payload = {"action": "dispatch", "prompt": args.prompt}
        for key, value in (
            ("access", args.access),
            ("seat", args.seat),
            ("role", args.role),
            ("bot", args.bot),
            ("session_id", args.session_id),
        ):
            if value is not None:
                payload[key] = value
        if args.implementer:
            payload["implementers"] = list(args.implementer)
        if args.isolation:
            payload["isolation"] = True
        return payload, 60.0
    if cmd == "status":
        payload = {"action": "status"}
        if args.invocation:
            payload["invocation_id"] = args.invocation
        for name in ("offset", "limit"):
            if (value := getattr(args, name)) is not None:
                if not args.invocation:
                    raise ValueError("Paging requires --invocation")
                payload[name] = value
        return payload, 30.0
    if cmd == "reply":
        return {
            "action": "reply",
            "invocation_id": args.invocation,
            "ask_id": args.ask_id,
            "message": args.message,
        }, 30.0
    if cmd == "answer-prompt":
        payload = {
            "action": "answer-prompt",
            "invocation_id": args.invocation,
            "prompt_id": args.prompt_id,
        }
        if args.decision is not None:
            payload["decision"] = args.decision
        if args.reason is not None:
            payload["reason"] = args.reason
        if args.answers_json is not None:
            try:
                parsed = json.loads(args.answers_json)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid --answers-json: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("--answers-json must be a JSON object")
            payload["answers"] = parsed
        return payload, 30.0
    return {"action": "cancel", "invocation_id": args.invocation}, 30.0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        payload, timeout = _payload_for_args(args)
    except ValueError as exc:
        response: dict[str, object] = {"ok": False, "code": "invalid_argument", "error": str(exc)}
    else:
        response = call_channel(payload, timeout=timeout)
    rendered = json.dumps(response, ensure_ascii=False) + "\n"
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(rendered.encode("utf-8"))
        buffer.flush()
    else:
        sys.stdout.write(rendered)
    return 0 if response.get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
