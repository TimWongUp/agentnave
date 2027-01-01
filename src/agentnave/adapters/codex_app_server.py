"""One `codex app-server` thread, turn after turn, owned by the provider supervisor (ADR-0120).

Usage: codex_app_server.py --permissions MODE [--sandbox MODE] [--turn-option NAME]...
       -- <app-server argv>

stdin carries one JSON turn per line: {"session_id", "cwd", "prompt", "model", "effort"}, and
"serviceTierForTurn" when the dispatch chose a speed; Codex applies that one to the turn alone and
leaves the thread's own tier as it was (ADR-0171). The first line starts a thread, or resumes the one it names; later lines must name the thread. Only
the options named by --turn-option may be set, so a process is reused only by turns that set the
same ones: a value can change between turns, but a setting cannot be cleared once a turn set it.
--one-shot exits after one turn without closing the input channel during that turn. The default
--keep-alive serves turns until stdin ends. Live steer frames can arrive while a turn is running.

--permissions is `approve-for-me` or `bypass` when the dispatch fixed approval, reviewer and
sandbox, and `config` when the app-server resolves them from its config layers (ADR-0120);
--sandbox, only with `config`, is the sandbox the caller set through `--config sandbox_mode`.

Requests carry what `codex exec` 0.173 sends its embedded app-server (codex-rs/exec/src/lib.rs):
no cwd on thread/start (the process's own directory is the default, so starting a thread never
records project trust), MODE's harness overrides (see _THREAD_OVERRIDES) and nothing else about
permissions, so the app-server resolves them from the same config layers exec would; each
turn/start carries exec's approval policy and, on a started thread, the cwd. thread/resume
carries what exec sends when the permissions were set for this run (see _resume_overrides) and
no cwd, so a resume under `config` keeps the permissions the session saved. Config warnings are
reported as exec reports them, on every turn.

stdout carries the events `codex exec --json` prints, ending every turn with exactly one
`turn.completed` or `turn.failed`; nothing is written between turns. A thread this bridge started,
or had to unarchive to resume, is archived before that last event, so it stays out of the Codex
app's recent chats; a thread found unarchived is the user's own and is left as it was. A protocol
failure ends the current turn with `turn.failed` and exits 1; there is nothing to fall back to. An
app-server that exits between turns ends the bridge too, so the service sees the provider gone.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, cast

from agentnave import __version__
from agentnave.json_text import json_text
from agentnave.native_sessions import clean_model
from agentnave.windows_supervisor import popen_args

LINE_LIMIT = 64 * 1024 * 1024
RPC_TIMEOUT = 120.0
STEER_TIMEOUT = 5.0
# A finished turn's result waits for this, so it is far shorter than RPC_TIMEOUT.
ARCHIVE_TIMEOUT = 15.0
# A cancelled run has two seconds before its process group is killed.
CANCEL_ARCHIVE_TIMEOUT = 1.0
END_TURN_TIMEOUT = 1.0
TURN_OPTIONS = ("model", "effort", "serviceTierForTurn")
# Notifications no turn event is made of; opting out keeps the pipe quiet.
_OPT_OUT = [
    "item/reasoning/textDelta",
    "item/reasoning/summaryTextDelta",
    "item/reasoning/summaryPartAdded",
    "item/commandExecution/outputDelta",
    "item/fileChange/outputDelta",
    "item/plan/delta",
    "turn/diff/updated",
]
# Items `codex exec --json` does not report.
_UNREPORTED_ITEMS = frozenset({"userMessage", "hookPrompt"})
_ITEM_FIELDS = (
    ("text", "text"),
    ("command", "command"),
    ("exitCode", "exit_code"),
    ("durationMs", "duration_ms"),
    ("server", "server"),
    ("tool", "tool"),
    ("query", "query"),
)
# The harness overrides `codex exec` builds its config with besides the --config overrides
# (codex-rs/exec/src/lib.rs, build_exec_config): --dangerously-bypass-approvals-and-sandbox sets
# never and full access; --approve-for-me only adds --config overrides, which the app-server is
# started with.
_THREAD_OVERRIDES: dict[str, dict[str, Any]] = {
    "approve-for-me": {},
    "bypass": {"approvalPolicy": "never", "sandbox": "danger-full-access"},
    "config": {},
}
_SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
_AUTO_REVIEWERS = frozenset({"auto_review", "guardian_subagent"})
# The config warning the app-server sends when a rules file does not parse, where exec exits
# before starting a turn (codex-rs/app-server/src/lib.rs exec_policy_config_warning;
# codex-rs/exec/src/lib.rs, check_execpolicy_for_warnings).
_RULES_ERROR = "Error parsing rules; custom rules not applied."
_PAGINATED_UNSUPPORTED = "paginated threads require thread/turns/list and thread/items/list support"
_CAMEL = re.compile(r"(?<=[a-z0-9])([A-Z])")
_USAGE = (
    "usage: codex_app_server.py --permissions MODE [--sandbox MODE] [--turn-option NAME]... "
    "[--one-shot | --keep-alive] -- <app-server argv>"
)
_STDOUT_LOCK = threading.Lock()


def emit(event: dict[str, Any]) -> None:
    with _STDOUT_LOCK:
        sys.stdout.buffer.write(json_text(event).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()


def _snake(name: str) -> str:
    return _CAMEL.sub(r"_\1", name).lower()


def _object(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


class RequestError(RuntimeError):
    def __init__(self, method: str, code: object, message: object) -> None:
        super().__init__(f"codex app-server {method} failed: {message}")
        self.code = code
        self.message = message


class Connection:
    """JSON-RPC over the app-server's stdio. A reader thread answers the server's requests at
    once, even between turns, and queues everything else for the main thread."""

    def __init__(self, argv: list[str]) -> None:
        executable = shutil.which(argv[0]) or argv[0]
        args, application = popen_args([executable, *argv[1:]])
        self.process = subprocess.Popen(
            args,
            executable=application,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,  # the provider's own stderr, which the service drains
        )
        self._write_lock = threading.Lock()
        self._torn = False  # a message was cut off while being written: nothing may follow it
        # The thread to archive: started here, or unarchived here to be resumed. Never a chat
        # the user keeps unarchived.
        self.owned: str | None = None
        self._messages: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._backlog: list[dict[str, Any]] = []
        self._closed = False
        self._counter = 0
        self._responses: dict[int, queue.Queue[dict[str, Any] | None]] = {}
        # A connection is opened for a turn; between turns the reader alone can see it end.
        self._state = threading.Lock()
        self._in_turn = True
        self._gone = False
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        threading.Thread(target=self._watch, daemon=True).start()

    def send(self, value: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        data = json.dumps(value, ensure_ascii=False).encode("utf-8") + b"\n"
        with self._write_lock:
            if self._torn:
                raise BrokenPipeError("the last message to codex app-server was cut off")
            self._torn = True
            self.process.stdin.write(data)
            self.process.stdin.flush()
            self._torn = False

    def _read(self) -> None:
        assert self.process.stdout is not None
        try:
            while line := self.process.stdout.readline(LINE_LIMIT + 1):
                if len(line) > LINE_LIMIT:
                    break
                try:
                    raw: object = json.loads(line)
                except ValueError:
                    continue  # a log line on stdout is not a protocol message
                message = _object(raw)
                if "method" in message and "id" in message:
                    self._answer(message)
                elif type(request_id := message.get("id")) is int:
                    with self._state:
                        if response := self._responses.pop(request_id, None):
                            response.put(message)
                elif message:
                    self._messages.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self._lost()

    def _watch(self) -> None:
        """The app-server exiting ends the connection even while something it started still
        holds its stdout open: what it wrote before exiting is read first."""
        self.process.wait()
        self._reader.join(timeout=1)
        self._lost()

    def _lost(self) -> None:
        with self._state:
            if self._gone:
                return
            self._gone = True
            for response in self._responses.values():
                response.put(None)
            self._responses.clear()
            if not self._in_turn:
                # Idle, with no turn to fail: end, so the kept process is not left dead.
                os._exit(1)
        self._messages.put(None)

    def begin_turn(self) -> None:
        with self._state:
            self._in_turn = True

    def end_turn(self) -> bool:
        """Whether the app-server is still there to serve the next turn."""
        with self._state:
            self._in_turn = False
            return not self._gone

    def _answer(self, request: dict[str, Any]) -> None:
        """Never approve anything: these runs have nobody to ask, as `codex exec` has not."""
        method = str(request.get("method"))
        if method == "mcpServer/elicitation/request":
            reply: dict[str, Any] = {
                "id": request["id"],
                "result": cancelled_elicitation(_object(request.get("params"))),
            }
        else:
            reply = {
                "id": request["id"],
                "error": {
                    "code": -32000,
                    "message": f"{method} is not supported in non-interactive AgentNave runs",
                },
            }
        with suppress(OSError):  # the server is gone; the reader sees its stdout close next
            self.send(reply)

    def _receive(self) -> dict[str, Any]:
        message = None if self._closed else self._messages.get()
        if message is None:
            self._closed = True
            raise RuntimeError("codex app-server exited")
        return message

    def request(
        self, method: str, params: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """Replies go only to their requester; notifications stay in arrival order."""
        response: queue.Queue[dict[str, Any] | None] = queue.Queue()
        with self._state:
            if self._gone:
                raise RuntimeError("codex app-server exited")
            self._counter += 1
            request_id = self._counter
            self._responses[request_id] = response
        try:
            self.send({"id": request_id, "method": method, "params": params})
            if timeout is None:
                timeout = STEER_TIMEOUT if method == "turn/steer" else RPC_TIMEOUT
            message = response.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"codex app-server {method} timed out") from None
        finally:
            with self._state:
                self._responses.pop(request_id, None)
        if message is None:
            raise RuntimeError("codex app-server exited")
        if "error" in message:
            error = _object(message.get("error"))
            raise RequestError(method, error.get("code"), error.get("message"))
        return _object(message.get("result"))

    def arrived(self) -> list[dict[str, Any]]:
        """What has arrived and not been read yet, kept for the turn."""
        while True:
            try:
                message = self._messages.get_nowait()
            except queue.Empty:
                return list(self._backlog)
            if message is None:
                self._messages.put(None)
                return list(self._backlog)
            self._backlog.append(message)

    def notification(self) -> dict[str, Any]:
        return self._backlog.pop(0) if self._backlog else self._receive()

    def forget_idle(self) -> None:
        """Drop what arrived between turns: none of it belongs to the next one."""
        self._backlog.clear()
        while True:
            try:
                message = self._messages.get_nowait()
            except queue.Empty:
                return
            if message is None:
                self._closed = True
                return

    def kill(self) -> None:
        """End an app-server that is not to be waited for."""
        self.begin_turn()
        self.process.kill()
        self.process.wait()
        self._lost()  # now, not when the reader notices: end_turn must already see it gone

    def close(self) -> None:
        self.begin_turn()  # the bridge is ending itself: an exit now is no idle loss
        if self.process.stdin is not None:
            with suppress(OSError):
                self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


def cancelled_elicitation(params: dict[str, Any]) -> dict[str, Any]:
    """Cancel as exec does, marking a tool-call approval as cancelled for want of a user."""
    result: dict[str, Any] = {"action": "cancel", "content": None}
    meta = _object(params.get("_meta"))
    if params.get("mode") == "form" and meta.get("codex_approval_kind") == "mcp_tool_call":
        result["_meta"] = {"codex_approval_cancellation_reason": "non_interactive"}
    return result


def handshake(connection: Connection) -> None:
    connection.request(
        "initialize",
        {
            "clientInfo": {"name": "agentnave", "title": "AgentNave", "version": __version__},
            "capabilities": {"experimentalApi": True, "optOutNotificationMethods": _OPT_OUT},
        },
    )
    connection.send({"method": "initialized"})


@dataclass(slots=True)
class Thread:
    id: str
    # What exec sends with every turn: the thread's resolved policy under auto review or
    # `--dangerously-bypass-approvals-and-sandbox` (whose never it was resolved from), else never.
    approval: object
    model: str | None
    # exec sends the cwd on a started thread's turn; a resumed thread keeps the one it saved.
    send_cwd: bool = True
    warnings: list[str] = field(default_factory=list[str])
    resumed: bool = False
    last_total_usage: dict[str, int] | None = None
    # Archiving also unloads the thread: it must be unarchived and resumed before another turn.
    archived: bool = False


def _resume_overrides(mode: str, sandbox: str | None) -> dict[str, Any]:
    """The permissions exec puts on thread/resume (thread_resume_params_from_config): a fixed
    mode's resolved values, which replace the session's saved ones; under `config` only a sandbox
    the caller set, so the rest stays as the session saved it."""
    if mode == "approve-for-me":
        return {
            "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review",
            "sandbox": "workspace-write",
        }
    if mode == "bypass":
        return dict(_THREAD_OVERRIDES["bypass"])
    return {} if sandbox is None else {"sandbox": sandbox}


def _thread(result: dict[str, Any], mode: str, *, send_cwd: bool, resumed: bool = False) -> Thread:
    thread_id = _object(result.get("thread")).get("id")
    if not isinstance(thread_id, str) or not thread_id:
        raise RuntimeError("codex app-server returned no thread id")
    # The policy the thread resolved is already the one requirements allow, as exec's is.
    resolved = result.get("approvalPolicy")
    auto_review = result.get("approvalsReviewer") in _AUTO_REVIEWERS
    approval = resolved if mode == "bypass" or auto_review else "never"
    return Thread(
        thread_id,
        approval,
        clean_model(result.get("model")),
        send_cwd=send_cwd,
        resumed=resumed,
    )


def archive_owned(connection: Connection, timeout: float | None = None) -> bool:
    """Archive the thread AgentNave owns, if any: best effort, as an older Codex has no
    thread/archive. False when the app-server is gone or did not answer, so that whether the
    thread is still loaded is unknown."""
    if connection.owned is None:
        return True
    try:
        connection.request(
            "thread/archive",
            {"threadId": connection.owned},
            timeout=ARCHIVE_TIMEOUT if timeout is None else timeout,
        )
    except RequestError:
        return True
    except (OSError, RuntimeError):
        return False
    connection.owned = None
    return True


def _is_archived(exc: RequestError, thread_id: str) -> bool:
    return exc.code == -32600 and f"{thread_id} is archived" in str(exc.message)


def _unarchive_and_resume(connection: Connection, params: dict[str, Any]) -> dict[str, Any]:
    # Owned before the request: whatever fails or is cancelled from here on, serve archives it.
    connection.owned = params["threadId"]
    try:
        connection.request("thread/unarchive", {"threadId": params["threadId"]})
    except RequestError:
        connection.owned = None  # refused: this bridge did not unarchive it
        raise
    return connection.request("thread/resume", params)


def _resume_params(turn: dict[str, Any], mode: str, sandbox: str | None) -> dict[str, Any]:
    params: dict[str, Any] = {
        "threadId": turn["session_id"],
        **_resume_overrides(mode, sandbox),
        "excludeTurns": True,
    }
    if turn.get("model") is not None:
        params["model"] = turn["model"]
    return params


def resume_thread(
    connection: Connection, turn: dict[str, Any], mode: str, sandbox: str | None
) -> Thread:
    """thread/resume as exec sends it for `codex exec resume <id>` without -C. An archived thread
    is unarchived for the turn and archived again after it."""
    params = _resume_params(turn, mode, sandbox)
    try:
        result = connection.request("thread/resume", params)
    except RequestError as exc:
        if not _is_archived(exc, params["threadId"]):
            raise
        result = _unarchive_and_resume(connection, params)
    return _thread(result, mode, send_cwd=False, resumed=True)


def reload_thread(
    connection: Connection,
    thread: Thread,
    turn: dict[str, Any],
    mode: str,
    sandbox: str | None,
) -> None:
    """Load a kept process's thread again after the last turn archived it. What the bridge
    tracks over turns (usage baseline, warnings, first model) stays."""
    result = _unarchive_and_resume(connection, _resume_params(turn, mode, sandbox))
    thread.archived = False
    thread.approval = _thread(result, mode, send_cwd=thread.send_cwd).approval


def open_thread(
    connection: Connection, turn: dict[str, Any], mode: str, sandbox: str | None = None
) -> Thread:
    """thread/start as exec sends it (thread_start_params_from_config), or thread/resume for a
    turn that names its session."""
    if turn.get("session_id") is not None:
        return resume_thread(connection, turn, mode, sandbox)
    params: dict[str, Any] = {
        **_THREAD_OVERRIDES[mode],
        "ephemeral": False,
        "historyMode": "paginated",
        "threadSource": "subagent",
    }
    if turn.get("model") is not None:
        params["model"] = turn["model"]
    try:
        result = connection.request("thread/start", params)
    except RequestError as exc:
        if exc.code != -32600 or exc.message != _PAGINATED_UNSUPPORTED:
            raise
        del params["historyMode"]
        result = connection.request("thread/start", params)
    thread = _thread(result, mode, send_cwd=True)
    connection.owned = thread.id
    return thread


def warning(message: dict[str, Any], thread_id: str) -> str | None:
    """A warning exec reports as an error item (event_processor_with_jsonl_output.rs)."""
    method = message.get("method")
    params = _object(message.get("params"))
    if method in ("configWarning", "deprecationNotice"):
        summary, details = params.get("summary"), params.get("details")
        if not isinstance(summary, str):
            return None
        return f"{summary} ({details})" if isinstance(details, str) and details else summary
    if method == "warning" and params.get("threadId") in (None, thread_id):
        text = params.get("message")
        return text if isinstance(text, str) else None
    return None


def emit_warning(text: str) -> None:
    emit({"type": "item.completed", "item": {"type": "error", "message": text}})


def item_event(kind: str, item: dict[str, Any], cwd: str = "") -> dict[str, Any] | None:
    """An app-server item as `codex exec --json` reports it, without bulky tool output."""
    item_type = item.get("type")
    if not isinstance(item_type, str) or item_type in _UNREPORTED_ITEMS:
        return None
    if item_type == "agentMessage" and kind != "item.completed":
        return None  # exec reports a reply once it is complete
    mapped: dict[str, Any] = {"id": item.get("id"), "type": _snake(item_type)}
    if item_type == "agentMessage" and isinstance(phase := item.get("phase"), str):
        mapped["phase"] = phase
    if isinstance(status := item.get("status"), str):
        mapped["status"] = _snake(status)
    for source, target in _ITEM_FIELDS:
        if source in item:
            mapped[target] = item[source]
    if item_type == "fileChange" and isinstance(changes := item.get("changes"), list):
        files: list[dict[str, str]] = []
        for raw in cast(list[object], changes)[:128]:
            change = _object(raw)
            if not isinstance(path := change.get("path"), str):
                continue
            if cwd and os.path.isabs(path):
                try:
                    path = os.path.relpath(path, cwd)
                except ValueError:
                    continue
            action = _object(change.get("kind")).get("type")
            files.append({"path": path, "action": str(action)})
        mapped["changes"] = files
    return {"type": kind, "item": mapped}


_USAGE_KEYS = (
    ("input_tokens", "inputTokens"),
    ("cached_input_tokens", "cachedInputTokens"),
    ("output_tokens", "outputTokens"),
    ("reasoning_output_tokens", "reasoningOutputTokens"),
)


def _extract_usage_counts(mapping: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for dst, src in _USAGE_KEYS:
        val = mapping.get(src)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            counts[dst] = val
    return counts


def _turn_usage(
    latest_total: dict[str, int] | None,
    base_total: dict[str, int] | None,
    last_only: dict[str, int] | None = None,
    *,
    resumed: bool = False,
) -> dict[str, Any] | None:
    """Compute per-turn usage from idempotent cumulative `total` snapshots.

    - Cold-resumed first turn (`resumed and base_total is None`): `thread/resume` with
      `excludeTurns=true` provides no reliable pre-turn baseline, so return None rather than
      guessing from `last` snapshots (which can be re-emitted on rate limits).
    - Fresh thread (`not resumed`): baseline is 0, so `latest_total` is the exact turn usage;
      if the stream emitted only `last` without `total`, fall back to `last_only`.
    - Warm subsequent turn (`base_total` known): `latest_total - base_total` is exact and
      idempotent against repeated rate-limit snapshots; all-zero deltas omit usage.
    """
    if resumed and base_total is None:
        return None
    if latest_total:
        if base_total is None:
            return dict(latest_total)
        delta: dict[str, Any] = {}
        for dst, _ in _USAGE_KEYS:
            if dst in latest_total:
                diff = latest_total[dst] - base_total.get(dst, 0)
                if diff < 0:
                    return None
                delta[dst] = diff
        if not delta or all(v == 0 for v in delta.values()):
            return None
        return delta
    if not resumed and last_only:
        return dict(last_only)
    return None


def turn_end(turn: dict[str, Any], usage: dict[str, Any] | None) -> dict[str, Any]:
    status = turn.get("status")
    if status == "completed":
        return {"type": "turn.completed", "usage": usage}
    message = _object(turn.get("error")).get("message")
    event: dict[str, Any] = {
        "type": "turn.failed",
        "error": {"message": message or f"codex turn {status}"},
    }
    if usage:
        event["usage"] = usage
    return event


def fail_on_rules_error(connection: Connection) -> None:
    """exec does not run a turn when a rules file does not parse; neither does the bridge."""
    for message in connection.arrived():
        params = _object(message.get("params"))
        if message.get("method") == "configWarning" and params.get("summary") == _RULES_ERROR:
            details = params.get("details")
            raise RuntimeError(f"Error loading rules:\n{details}" if details else _RULES_ERROR)


def run_turn(
    connection: Connection, thread: Thread, turn: dict[str, Any], inputs: TurnInput
) -> dict[str, Any]:
    """turn/start as exec sends it: the approval policy and a started thread's cwd, nothing
    else on permissions."""
    # A kept thread may receive a different model on a later turn. Never report its
    # original model for an override, or promote the request itself to a native report.
    opened = {"type": "thread.started", "thread_id": thread.id}
    if thread.model and turn.get("model") in (None, thread.model):
        opened["model"] = thread.model
    emit(opened)
    # A new exec process reports the config's warnings again on every run.
    for text in thread.warnings:
        emit_warning(text)
    params: dict[str, Any] = {
        "threadId": thread.id,
        "turnTrigger": "exec",
        "input": [{"type": "text", "text": turn["prompt"], "text_elements": []}],
        "approvalPolicy": thread.approval,
    }
    if thread.send_cwd:
        params["cwd"] = turn["cwd"]
    for name in TURN_OPTIONS:
        if turn.get(name) is not None:
            params[name] = turn[name]
    started = connection.request("turn/start", params)
    turn_id = _object(started.get("turn")).get("id")
    if not isinstance(turn_id, str) or not turn_id:
        raise RuntimeError("codex app-server returned no turn id")
    inputs.set_target(connection, thread.id, turn_id)
    base_total = thread.last_total_usage
    latest_total: dict[str, int] | None = None
    last_only: dict[str, int] | None = None
    while True:
        message = connection.notification()
        if (text := warning(message, thread.id)) is not None:
            emit_warning(text)
            if message.get("method") != "warning":
                thread.warnings.append(text)
            continue
        method = message.get("method")
        params = _object(message.get("params"))
        if params.get("threadId") != thread.id:
            continue  # another thread's work, such as a subagent's, is reported by its items
        turn_payload = _object(params.get("turn"))
        if params.get("turnId", turn_payload.get("id", turn_id)) != turn_id:
            continue
        if method == "turn/started":
            emit({"type": "turn.started"})
        elif method == "model/rerouted" and params.get("turnId") == turn_id:
            if model := clean_model(params.get("toModel")):
                emit({"type": "model.rerouted", "model": model})
        elif method == "item/agentMessage/delta" and params.get("turnId") == turn_id:
            if isinstance(delta := params.get("delta"), str) and isinstance(
                key := params.get("itemId"), str
            ):
                emit({"type": "agentnave_timeline_delta", "item_id": key, "delta": delta})
        elif method in ("item/started", "item/completed"):
            kind = "item.started" if method == "item/started" else "item.completed"
            if event := item_event(kind, _object(params.get("item")), turn["cwd"]):
                emit(event)
        elif method == "error":
            emit({"type": "error", "message": _object(params.get("error")).get("message")})
        elif method == "thread/tokenUsage/updated":
            token_usage = _object(params.get("tokenUsage"))
            if total := _extract_usage_counts(_object(token_usage.get("total"))):
                latest_total = total
            elif last := _extract_usage_counts(_object(token_usage.get("last"))):
                last_only = last
        elif method == "turn/completed":
            usage = _turn_usage(latest_total, base_total, last_only, resumed=thread.resumed)
            if latest_total:
                thread.last_total_usage = latest_total
            return turn_end(turn_payload, usage)


def validate_turn(turn: dict[str, Any], allowed: frozenset[str]) -> None:
    if not isinstance(turn.get("prompt"), str) or not isinstance(turn.get("cwd"), str):
        raise ValueError("a turn needs a prompt and a cwd")
    for name in TURN_OPTIONS:
        if (turn.get(name) is not None) != (name in allowed):
            raise ValueError(
                f"this Codex process was started for turns that set: {sorted(allowed)}"
            )


class TurnInput:
    """Read turns and steer frames while the main thread consumes Codex notifications."""

    def __init__(self) -> None:
        self.turns: queue.Queue[dict[str, Any] | ValueError | OSError | None] = queue.Queue()
        self._condition = threading.Condition()
        self._active = False
        self._seq = 0
        self._target: tuple[Connection, str, str] | None = None
        self._in_flight: set[threading.Thread] = set()
        # Use a separate stream so one-shot shutdown never waits on the stdin buffer's lock.
        fd = os.dup(sys.stdin.fileno())
        threading.Thread(target=self._read, args=(fd,), daemon=True).start()

    def _read(self, fd: int) -> None:
        try:
            with os.fdopen(fd, "rb") as stream:
                for line in stream:
                    frame = _object(json.loads(line))
                    if frame.get("type") == "agentnave_steer":
                        self._steer(frame)
                    else:
                        with self._condition:
                            self._seq += 1
                            self._active = True
                            self._target = None
                        self.turns.put(frame)
        except (ValueError, OSError) as exc:
            self.turns.put(exc)
        finally:
            self.turns.put(None)

    def read_turn(self) -> dict[str, Any] | None:
        turn = self.turns.get()
        if isinstance(turn, (ValueError, OSError)):
            raise turn
        return turn

    def set_target(self, connection: Connection, thread_id: str, turn_id: str) -> None:
        with self._condition:
            self._target = (connection, thread_id, turn_id)

    def end_turn(self) -> None:
        """Stop steering: until finish_turn, a steer that still arrives is rejected."""
        with self._condition:
            self._target = None
            self._condition.wait_for(lambda: not self._in_flight, timeout=END_TURN_TIMEOUT)
            # A late reply must not emit an ACK after the terminal event or in another turn.
            self._in_flight.clear()

    def finish_turn(self) -> None:
        """Nothing is answered from here on: the terminal event is next."""
        with self._condition:
            self._active = False

    def _steer(self, frame: dict[str, Any]) -> None:
        steer_id, message = frame.get("steer_id"), frame.get("message")
        if not isinstance(steer_id, str) or not isinstance(message, str):
            return
        ack = {"type": "agentnave_steer_ack", "steer_id": steer_id}
        with self._condition:
            if not self._active:
                return
            if frame.get("turn_seq") != self._seq or self._target is None:
                reason = (
                    "stale turn sequence"
                    if frame.get("turn_seq") != self._seq
                    else "no active turn to steer"
                )
                emit({**ack, "status": "rejected", "reason": reason})
                return
            worker = threading.Thread(
                target=self._send_steer, args=(*self._target, message, ack), daemon=True
            )
            self._in_flight.add(worker)
            worker.start()

    def _send_steer(
        self,
        connection: Connection,
        thread_id: str,
        turn_id: str,
        message: str,
        ack: dict[str, str],
    ) -> None:
        try:
            result = connection.request(
                "turn/steer",
                {
                    "threadId": thread_id,
                    "expectedTurnId": turn_id,
                    "input": [{"type": "text", "text": message, "text_elements": []}],
                },
            )
            if result.get("turnId") == turn_id:
                ack.update(status="accepted", provider_ref=turn_id)
        except RequestError as exc:
            ack.update(status="rejected", reason=str(exc.message))
        except (OSError, RuntimeError):
            # Losing the transport does not prove that Codex rejected the steer.
            pass
        finally:
            with self._condition:
                worker = threading.current_thread()
                if worker in self._in_flight:
                    self._in_flight.remove(worker)
                    self._condition.notify_all()
                    if "status" in ack:
                        emit(ack)


@dataclass(frozen=True, slots=True)
class Args:
    mode: str
    sandbox: str | None
    allowed: frozenset[str]
    command: list[str]
    one_shot: bool = False


def parse_args(argv: list[str]) -> Args:
    if "--" not in argv:
        raise ValueError(_USAGE)
    split = argv.index("--")
    options, command = argv[:split], argv[split + 1 :]
    lifecycle = [flag for flag in options if flag in ("--one-shot", "--keep-alive")]
    options = [flag for flag in options if flag not in lifecycle]
    pairs = list(zip(options[::2], options[1::2], strict=False))
    names = [value for flag, value in pairs if flag == "--turn-option"]
    modes = [value for flag, value in pairs if flag == "--permissions"]
    sandboxes = [value for flag, value in pairs if flag == "--sandbox"]
    if (
        not command
        or len(lifecycle) > 1
        or len(options) != 2 * (len(names) + len(modes) + len(sandboxes))
        or set(names) - set(TURN_OPTIONS)
        or len(modes) != 1
        or modes[0] not in _THREAD_OVERRIDES
        or len(sandboxes) > 1
        or (sandboxes and (modes[0] != "config" or sandboxes[0] not in _SANDBOXES))
    ):
        raise ValueError(_USAGE)
    return Args(
        modes[0],
        sandboxes[0] if sandboxes else None,
        frozenset(names),
        command,
        lifecycle == ["--one-shot"],
    )


def serve(args: Args) -> int:
    connection: Connection | None = None
    thread: Thread | None = None
    served: str | None = None
    # An owned thread whose app-server was lost before it was known to be archived.
    unsettled: str | None = None
    inputs = TurnInput()
    try:
        try:
            while (turn := inputs.read_turn()) is not None:
                validate_turn(turn, args.allowed)
                if served is not None and turn.get("session_id") != served:
                    raise ValueError(f"this Codex process serves thread {served} only")
                if connection is None:
                    connection = Connection(args.command)
                    handshake(connection)
                    connection.owned, unsettled = unsettled, None
                connection.begin_turn()
                if thread is None:
                    thread = open_thread(connection, turn, args.mode, args.sandbox)
                    served = thread.id
                    fail_on_rules_error(connection)
                else:
                    if thread.archived:
                        reload_thread(connection, thread, turn, args.mode, args.sandbox)
                    # Also what reloading sent: run_turn repeats the thread's warnings itself.
                    connection.forget_idle()
                end = run_turn(connection, thread, turn, inputs)
                inputs.end_turn()
                # Before the terminal event: the service then records where the rollout file is,
                # and a kept process is reused only while that stays the same (ADR-0120).
                owned = connection.owned
                settled = archive_owned(connection)
                thread.archived = owned is not None and connection.owned is None
                if not settled:
                    connection.kill()
                inputs.finish_turn()
                emit(end)
                if args.one_shot:
                    return 0
                if not connection.end_turn():
                    # The service may already count on this process for the next turn, so stay:
                    # that turn resumes the thread on a new app-server.
                    unsettled = connection.owned
                    connection.kill()
                    connection.close()
                    connection = thread = None
            return 0
        except (OSError, ValueError, RuntimeError) as exc:
            inputs.end_turn()
            if connection is not None and not archive_owned(connection):
                connection.kill()
            inputs.finish_turn()
            emit({"type": "turn.failed", "error": {"message": str(exc)}})
            return 1
    except SystemExit:  # cancelled: see _terminated
        if connection is not None:
            archive_owned(connection, CANCEL_ARCHIVE_TIMEOUT)
            connection.kill()
        raise
    finally:
        if connection is not None:
            connection.close()


def _terminated(signum: int, _frame: object) -> None:
    """Unwind, so a cancelled run's thread is archived if the app-server still answers. The
    whole process group gets the signal, and is killed when the service's grace ends."""
    signal.signal(signum, signal.SIG_IGN)
    raise SystemExit(128 + signum)


def main() -> None:
    try:
        args = parse_args(sys.argv[1:])
    except ValueError as exc:
        emit({"type": "turn.failed", "error": {"message": str(exc)}})
        raise SystemExit(2) from None
    signal.signal(signal.SIGTERM, _terminated)
    raise SystemExit(serve(args))


if __name__ == "__main__":
    main()
