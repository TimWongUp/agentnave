"""Minimal stdlib-only worker client for AgentNave's controlled data primitives (ADR-0143, ADR-0144, ADR-0147).

Physically exposes only: ask, milestone, note, fetch-ref, recall-memory, dispatch, propose-bot.
Imports zero orchestration, MCP, or management code.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ENV_ENDPOINT = "AGENTNAVE_WORKER_ENDPOINT"
ENV_AUTH = "AGENTNAVE_WORKER_AUTH"
ENV_DROPBOX = "AGENTNAVE_WORKER_DROPBOX"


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
    if endpoint:
        try:
            return _send_http(endpoint, token, payload, timeout=timeout)
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode("utf-8"))
            except Exception:
                return {"ok": False, "code": f"http_{exc.code}", "error": str(exc)}
        except (urllib.error.URLError, OSError, TimeoutError):
            if not dropbox_raw:
                return {"ok": False, "code": "unreachable", "error": "Worker endpoint unreachable"}
    if dropbox_raw:
        return _send_dropbox(Path(dropbox_raw), token, payload, timeout=timeout)
    return {"ok": False, "code": "not_configured", "error": "No worker transport configured"}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agentnave.collab.worker_cli",
        description="Controlled worker channel for task data and read-only bot memory.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ask = sub.add_parser("ask", help="Ask the boss a non-permission clarification question")
    ask.add_argument("question", help="Question text")
    ask.add_argument("--context", default=None, help="Optional brief context")
    ask.add_argument("--no-wait", action="store_true", help="Return immediately with ask_id")
    ask.add_argument("--timeout", type=float, default=300.0, help="Wait timeout in seconds")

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

    dispatch = sub.add_parser(
        "dispatch",
        help="Dispatch a one-way child task to a configured bot team member (returns immediately)",
    )
    dispatch.add_argument(
        "--target", required=True, help="Authorized team member bot id or seat id"
    )
    dispatch.add_argument(
        "--kind",
        choices=("bot", "seat"),
        default=None,
        help="Target kind (optional when id is unambiguous in your team roster)",
    )
    dispatch.add_argument("--prompt", required=True, help="Self-contained brief for the child task")
    dispatch.add_argument("--cwd", default=None, help="Optional absolute working directory")
    dispatch.add_argument(
        "--access",
        choices=("read", "write"),
        default="read",
        help="Declared access tier (default read; write auto-isolates on concurrent checkouts)",
    )
    dispatch.add_argument("--title", default=None, help="Optional short task title")
    dispatch.add_argument(
        "--source-result",
        action="append",
        default=[],
        help="Child invocation_id from the woken results that triggered this dispatch (repeatable)",
    )

    propose = sub.add_parser(
        "propose-bot",
        help="Post a Create-Bot proposal card to the steward direct chat (steward only; never writes disk)",
    )
    propose.add_argument("--id", required=True, help="Suggested bot slug id")
    propose.add_argument("--name", required=True, help="Suggested bot display name")
    propose.add_argument("--description", required=True, help="One-line description (<= 200 chars)")
    propose.add_argument("--persona", default=None, help="Optional persona draft text")
    propose.add_argument(
        "--provider",
        choices=("claude", "codex", "antigravity"),
        default=None,
        help="Optional suggested CLI provider",
    )
    propose.add_argument("--account", default=None, help="Optional suggested clean account id")
    propose.add_argument("--model", default=None, help="Optional suggested model id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "ask":
        payload: dict[str, object] = {
            "action": "ask",
            "question": args.question,
            "wait_reply": not args.no_wait,
            "timeout_seconds": args.timeout,
        }
        if args.context:
            payload["context"] = args.context
        response = call_channel(payload, timeout=max(10.0, args.timeout + 10.0))
    elif args.command == "milestone":
        payload = {"action": "milestone", "phase": args.phase, "summary": args.summary}
        if args.commit_oid:
            payload["commit_oid"] = args.commit_oid
        if args.artifact:
            payload["artifacts"] = list(args.artifact)
        response = call_channel(payload, timeout=30.0)
    elif args.command == "note":
        response = call_channel({"action": "note", "body": args.body}, timeout=30.0)
    elif args.command == "fetch-ref":
        response = call_channel({"action": "fetch-ref", "ref": args.ref}, timeout=30.0)
    elif args.command == "recall-memory":
        payload = {"action": "recall-memory", "query": args.query}
        if args.limit is not None:
            payload["limit"] = args.limit
        response = call_channel(payload, timeout=30.0)
    elif args.command == "propose-bot":
        payload = {
            "action": "propose-bot",
            "id": args.id,
            "name": args.name,
            "description": args.description,
        }
        if args.persona is not None:
            payload["persona"] = args.persona
        if args.provider is not None:
            payload["provider"] = args.provider
        if args.account is not None:
            payload["account"] = args.account
        if args.model is not None:
            payload["model"] = args.model
        response = call_channel(payload, timeout=30.0)
    else:
        payload = {
            "action": "dispatch",
            "target": args.target,
            "prompt": args.prompt,
            "access": args.access,
        }
        if args.kind is not None:
            payload["kind"] = args.kind
        if args.cwd is not None:
            payload["cwd"] = args.cwd
        if args.title is not None:
            payload["title"] = args.title
        if args.source_result:
            payload["source_result_ids"] = list(args.source_result)
        response = call_channel(payload, timeout=60.0)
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
