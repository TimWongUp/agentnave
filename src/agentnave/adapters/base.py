"""Provider adapter protocol and shared helpers."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from agentnave.background_tasks import BackgroundTasksState
from agentnave.dispatch_prompt import DispatchState
from agentnave.models import (
    InvocationRequest,
    InvocationStatus,
    ProviderActivity,
    ProviderOption,
    TokenUsage,
)
from agentnave.native_prompts import NativePrompt
from agentnave.native_sessions import clean_model as clean_model
from agentnave.native_sessions import object_dict as object_dict
from agentnave.native_sessions import parse_json_object as parse_json_object
from agentnave.timeline import Update, from_activity

# Common install locations for provider CLIs when the host passes a minimal PATH.
PROVIDER_BIN_DIRS = (
    "~/.local/bin",
    "~/.grok/bin",
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "~/.bun/bin",
    "~/.npm-global/bin",
    "~/.volta/bin",
    "~/.cargo/bin",
    # Windows: npm's global prefix, the per-user Node install (its `node` runs ZCode's
    # bundle), and the installers that add their own bin directory.
    "~/AppData/Roaming/npm",
    "~/AppData/Local/Programs/nodejs",
    "~/AppData/Local/ZCode/bin",
)


def provider_bin_dirs() -> list[str]:
    """Existing common install directories, resolved on every call."""
    found: list[str] = []
    for entry in PROVIDER_BIN_DIRS:
        path = os.path.expanduser(entry)
        if os.path.isdir(path) and path not in found:
            found.append(path)
    return found


def resolve_executable(name: str, preferred: Iterable[str] = ()) -> str:
    """Absolute provider path, or the bare name so launch reports it as missing.

    Resolution runs on every prepare, so installing or removing a CLI takes effect
    on the next call. Windows resolves `PATHEXT` suffixes itself, so the same fallback
    finds `codex.cmd` and `codex.exe` there too.
    """
    for candidate in preferred:
        executable = shutil.which(os.path.expanduser(candidate))
        if executable is not None:
            return executable
    executable = shutil.which(name)
    if executable is None:
        executable = shutil.which(name, path=os.pathsep.join(provider_bin_dirs()))
    return os.path.abspath(executable) if executable is not None else name


@dataclass(frozen=True, slots=True)
class PreparedCommand:
    argv: tuple[str, ...]
    cwd: Path
    stdin: bytes | None = None
    cleanup_paths: tuple[Path, ...] = ()
    capture_line: Callable[[bytes], bytes] | None = None
    # Given the head of a line above the capture limit, True drops it instead of failing.
    skip_oversized_line: Callable[[bytes], bool] | None = None
    # A new native session the provider was told to create, so a run stopped before the
    # provider reports its id can still be continued.
    session_id: str | None = None
    keep_stdin_open: bool = False
    unset_env: tuple[str, ...] = ()
    # Set in the child only, after the inherited environment is built.
    extra_env: Mapping[str, str] = field(default_factory=lambda: {})
    # Create this private directory only when the invocation starts; its name is exposed to the
    # helper through this environment variable and removed after the process tree stops.
    temp_dir_env: str | None = None
    # This command reports its model in its own result; do not consult external session logs.
    model_from_result_only: bool = False
    # The process can serve later turns of the same native session (ADR-0120): stdin carries
    # one turn per line and stays open, the Adapter's terminal event ends each turn, nothing is
    # written to stdout between turns, and the service may keep the process after a turn that
    # succeeded and write the next resume's stdin to it instead of starting another.
    keep_alive: bool = False
    # For a keep_alive command: what else a kept process depends on (such as the provider's
    # config files), read again for every launch from the environment the process gets, so a
    # change starts a new process.
    launch_inputs: Callable[[Mapping[str, str]], object] | None = None
    # For a keep_alive command: the native session's stored state (such as its log file's size
    # and time), so a session continued elsewhere is not served by a stale kept process.
    session_state: Callable[[Mapping[str, str], str], object] | None = None
    # For a keep_alive command: the one-off command to run when its process would not be kept
    # (an isolated run) or a resume that no kept process serves.
    unkept: PreparedCommand | None = None
    # Set by the service when this command's prompt carries the bot context, so only a session
    # that received it is recorded as holding it.
    bot_context_sent: bool = False
    # Account scope resolved at prepare() time so settlement records delivery against the
    # account home the child actually ran with even if accounts.json is edited mid-run.
    bot_context_account: str | None = None
    dispatch_state: DispatchState | None = None  # Ordinary notes at launch, for successful resumes.
    # When set, InvocationManager skips the legacy per-provider random spawn stagger and instead
    # holds a cross-process FIFO launch gate keyed by this callable's returned shared cache
    # directory from before spawn until `adapter.launch_ready_event(event)` fires or the
    # supervisor finishes reaping the process tree.
    launch_gate_dir: Callable[[Mapping[str, str]], Path] | None = None


@dataclass(frozen=True, slots=True)
class SteerAck:
    steer_id: str
    status: Literal["accepted", "rejected"]
    reason: str | None = None
    provider_ref: str | None = None


def encode_steer_frame(message: str, *, steer_id: str, turn_seq: int) -> bytes:
    """Wire format shared by adapters that accept live steer frames over helper stdin."""
    return (
        json.dumps(
            {
                "type": "agentnave_steer",
                "steer_id": steer_id,
                "turn_seq": turn_seq,
                "message": message,
            },
            ensure_ascii=False,
        ).encode()
        + b"\n"
    )


def parse_steer_ack_event(event: dict[str, object]) -> SteerAck | None:
    """Parse an `agentnave_steer_ack` helper event into a validated SteerAck."""
    if event.get("type") != "agentnave_steer_ack":
        return None
    steer_id, status = event.get("steer_id"), event.get("status")
    if not isinstance(steer_id, str) or status not in ("accepted", "rejected"):
        return None
    reason, provider_ref = event.get("reason"), event.get("provider_ref")
    return SteerAck(
        steer_id,
        status,
        reason if isinstance(reason, str) else None,
        provider_ref if isinstance(provider_ref, str) else None,
    )


@dataclass(frozen=True, slots=True)
class UsageQuery:
    """A CLI's own command that reports its quota windows, run by the service (ADR-0081)."""

    argv: tuple[str, ...]
    # Reads the command's output into the time the quota that ran out resets, if it can.
    parse: Callable[[bytes, datetime], datetime | None]
    # Written to the command's stdin; with none, stdin is closed at once.
    stdin: bytes | None = None
    # With a command that keeps running, whether the output so far holds the answer.
    complete: Callable[[bytes], bool] | None = None
    # Inherited environment the command must not see, as for a dispatch.
    unset_env: tuple[str, ...] = ()
    # Seconds the command may take; None takes the service's usual bound.
    timeout: float | None = None


@dataclass(frozen=True, slots=True)
class ParsedProviderResult:
    status: InvocationStatus
    output: str
    session_id: str | None = None
    error_message: str | None = None
    warnings: tuple[str, ...] = ()
    usage: TokenUsage | None = None


class ProviderAdapter(Protocol):
    name: str
    options_description: str
    default_host_cli_mode: Literal["subagent", "launch"]
    paired_options: Mapping[str, frozenset[str]]
    # Options earlier versions saved in meeting seat records and this one no longer takes;
    # a resumed seat drops them (ADR-0136).
    retired_options: frozenset[str]
    # The environment variable holding a named account's configuration directory (ADR-0108),
    # and where the default account keeps it; None when the CLI takes no named account.
    account_env: str | None
    account_home: str
    persona_filename: str | None

    def unmodeled_options(
        self, options: Mapping[str, ProviderOption]
    ) -> dict[str, ProviderOption]: ...

    def option_args(self, request: InvocationRequest) -> tuple[str, ...]: ...

    def is_installed(self) -> bool: ...

    def launch_probe(self, request: InvocationRequest) -> Callable[[], object] | None: ...

    def prepare(self, request: InvocationRequest) -> PreparedCommand: ...

    def can_answer_questions(self, request: InvocationRequest) -> bool: ...

    def extra_task_instructions(self, request: InvocationRequest) -> str | None: ...

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult: ...

    def parse_prepared(
        self, prepared: PreparedCommand, returncode: int, stdout: bytes, stderr: bytes
    ) -> ParsedProviderResult: ...

    def quota_reset(self, stdout: bytes, stderr: bytes, now: datetime) -> datetime | None: ...

    def usage_query(self, model: str | None) -> UsageQuery | None: ...

    def quota_group(self, model: str) -> str | None: ...

    def model_spellings(self, model: str) -> tuple[str, ...]: ...

    def fast_refusal(
        self, model: str, cwd: Path, published: Collection[str], account_dir: str | None
    ) -> str | None: ...

    def activity(self, event: dict[str, object]) -> ProviderActivity | None: ...

    def timeline(
        self, event: dict[str, object], activity: ProviderActivity | None
    ) -> Iterable[Update]: ...

    def terminal_event(self, event: dict[str, object]) -> bool: ...

    def launch_ready_event(self, event: dict[str, object]) -> bool: ...

    def is_progress(self, event: dict[str, object], activity: ProviderActivity | None) -> bool: ...

    def event_model(self, event: dict[str, object]) -> str | None: ...

    def event_effort(self, event: dict[str, object]) -> str | None: ...

    def event_session_id(self, event: dict[str, object]) -> str | None: ...

    def session_model(
        self, session_id: str | None, *, since: datetime, home: Path | None = None
    ) -> str | None: ...

    def prompt_event(self, event: dict[str, object]) -> NativePrompt | None: ...

    def background_tasks_event(self, event: dict[str, object]) -> BackgroundTasksState | None: ...

    def encode_prompt_answer(self, answer: dict[str, object]) -> bytes: ...

    def supports_steer(self, request: InvocationRequest) -> bool: ...

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes: ...

    def steer_ack_event(self, event: dict[str, object]) -> SteerAck | None: ...

    def account_warnings(self, environment: Mapping[str, str]) -> list[str]: ...


class AdapterHooks:
    """What most CLIs do not need: the defaults of the optional ProviderAdapter hooks."""

    name: str
    executable_name: str | None = None
    options_description = ""
    default_host_cli_mode: Literal["subagent", "launch"] = "subagent"
    paired_options: Mapping[str, frozenset[str]] = {}
    retired_options: frozenset[str] = frozenset({"restricted_tools"})
    account_env: str | None = None
    account_home = ""
    persona_filename: str | None = None

    def unmodeled_options(self, options: Mapping[str, ProviderOption]) -> dict[str, ProviderOption]:
        """Saved model options that still apply when the CLI chooses the model itself."""
        return dict(options)

    def quota_group(self, model: str) -> str | None:
        return None

    def model_spellings(self, model: str) -> tuple[str, ...]:
        """Every name the CLI takes for this model, `model` first."""
        return (model,)

    def parse(self, returncode: int, stdout: bytes, stderr: bytes) -> ParsedProviderResult:
        raise NotImplementedError

    def quota_reset(self, stdout: bytes, stderr: bytes, now: datetime) -> datetime | None:
        return None

    def usage_query(self, model: str | None) -> UsageQuery | None:
        """The CLI's own usage command for the quota this model ran out of, if it has one."""
        return None

    def parse_prepared(
        self, prepared: PreparedCommand, returncode: int, stdout: bytes, stderr: bytes
    ) -> ParsedProviderResult:
        return self.parse(returncode, stdout, stderr)

    def executable_path(self) -> str:
        return resolve_executable(self.executable_name or self.name)

    def launch_probe(self, request: InvocationRequest) -> Callable[[], object] | None:
        """What prepare must ask the CLI itself first, if anything. It runs on a worker thread and
        must neither raise nor leave anything behind: a cancelled dispatch abandons it."""
        return None

    def is_installed(self) -> bool:
        """Resolve the launch executable without preparing a command or starting a process."""
        return os.path.isabs(self.executable_path())

    def timeline(
        self, event: dict[str, object], activity: ProviderActivity | None
    ) -> Iterable[Update]:
        # The activity feed carries only the end of a long text, which may start inside a
        # credential: the message itself is taken whole from its event.
        if activity is not None and (end := activity.public_output):
            for text in (event.get("text"), event.get("data")):
                if isinstance(text, str) and len(text) > len(end) and text.endswith(end):
                    activity = replace(activity, public_output=text)
                    break
        return from_activity(activity)

    def terminal_event(self, event: dict[str, object]) -> bool:
        """Whether this native event is the invocation's final outcome (ADR-0095).

        Once it is seen, the service stops the process tree if it has not exited within the grace
        period and parses with exit status 0. Execution blockers observed on or after this event
        still record provider cooldown, but are suppressed from running-time ``execution_blocked``
        alerts so the caller is notified once at terminal settlement (ADR-0039 / ADR-0104). Only
        declare it when the turn ends the invocation. A single-turn wrapper like ``claude_tui``
        may keep stdin open if it emits exactly one final ``result`` after cleanup.
        A ``keep_alive`` command is the exception: there
        it ends one turn, which is settled at once with no grace, and the process may be kept for
        the next one (ADR-0120).
        """
        return False

    def launch_ready_event(self, event: dict[str, object]) -> bool:
        """Whether this native event signals cold-start initialization completed (safe to release
        a shared-directory launch gate without waiting for the model turn)."""
        return False

    def is_progress(self, event: dict[str, object], activity: ProviderActivity | None) -> bool:
        """Whether this native event shows the CLI doing work, for the no-progress reminder
        (ADR-0116). ``activity`` is what ``activity(event)`` returned for it. Retry notices and
        heartbeats say the process is alive, not that the task moved, so they do not count; an
        Adapter overrides this for the ones its own protocol sends."""
        return activity is None or activity.kind != "retry"

    def event_model(self, event: dict[str, object]) -> str | None:
        """The main assistant's model named by one native stream event."""
        return None

    def event_effort(self, event: dict[str, object]) -> str | None:
        """The confirmed reasoning effort named by one native stream event."""
        return None

    def event_session_id(self, event: dict[str, object]) -> str | None:
        """The run's own native session named by one stream event, read as ``parse`` reads it,
        so it can be saved before the run ends."""
        return None

    def session_model(
        self, session_id: str | None, *, since: datetime, home: Path | None = None
    ) -> str | None:
        """The model a finished run used, read from the CLI's own files when it streams none."""
        return None

    def prompt_event(self, event: dict[str, object]) -> NativePrompt | None:
        return None

    def background_tasks_event(self, event: dict[str, object]) -> BackgroundTasksState | None:
        return None

    def can_answer_questions(self, request: InvocationRequest) -> bool:
        """Whether this run can relay live questions back to the caller (ADR-0114)."""
        return False

    def extra_task_instructions(self, request: InvocationRequest) -> str | None:
        """Optional CLI-specific task instructions assembled by InvocationManager.prepare() (ADR-0151)."""
        return None

    def encode_prompt_answer(self, answer: dict[str, object]) -> bytes:
        raise ValueError("this adapter does not support native prompts")

    def supports_steer(self, request: InvocationRequest) -> bool:
        """Whether this adapter supports safe live steering frames without breaking turn/prompt semantics (ADR-0143)."""
        return False

    def encode_steer(self, message: str, *, steer_id: str, turn_seq: int) -> bytes:
        raise ValueError("this adapter does not support live steer")

    def steer_ack_event(self, event: dict[str, object]) -> SteerAck | None:
        return None

    def fast_refusal(
        self, model: str, cwd: Path, published: Collection[str], account_dir: str | None
    ) -> str | None:
        """Why this CLI cannot run `model` with the `fast` option, None when it can (ADR-0171).
        `published` are the names the App read from the CLI's own model picker; `account_dir` is a
        named account's configuration directory, None for the default account."""
        return f"{self.name} has no fast option"

    def account_warnings(self, environment: Mapping[str, str]) -> list[str]:
        """What in the inherited environment may decide the login instead of the account's."""
        return []


def listed_spelling(adapter: ProviderAdapter, model: str, listed: Collection[str] | None) -> str:
    """How the CLI's current list spells `model`; `model` itself when the list is unknown or
    names it under no spelling."""
    if not listed or model in listed:
        return model
    return next((name for name in adapter.model_spellings(model) if name in listed), model)


def session_field(event: dict[str, object], key: str) -> str | None:
    value = event.get(key)
    return value if isinstance(value, str) and value.strip() else None


def brief(value: object, limit: int = 512) -> str | None:
    """Bound only explicitly selected public fields; never stringify arbitrary payloads."""
    return value[-limit:] if isinstance(value, str) and value else None


def parse_json_lines(text: str) -> list[dict[str, object]]:
    return [payload for line in text.splitlines() if (payload := parse_json_object(line))]


def failure_status(text: str) -> InvocationStatus:
    lowered = text.lower()
    blocked_markers = (
        "permission denied",
        "permission required",
        "approval required",
        "authentication failed",
        "authentication required",
        "not authenticated",
        "/login command",
        "login required",
    )
    return (
        InvocationStatus.BLOCKED
        if any(marker in lowered for marker in blocked_markers)
        else InvocationStatus.FAILED
    )


def error_summary(text: str, fallback: str, limit: int = 512) -> str:
    normalized = " ".join(text.split())
    return (normalized or fallback)[:limit]


FAST_OPTION = (
    "fast (boolean; the CLI's faster, costlier mode, only for models that have it; set it only "
    "when the user explicitly asks)"
)


def fast_option(request: InvocationRequest) -> bool | None:
    """The `fast` option: on, off, or None to leave the CLI's own setting alone."""
    fast = request.provider_options.get("fast")
    if fast is not None and not isinstance(fast, bool):
        raise ValueError(f"{request.provider} fast must be true or false")
    return fast


def option_args(request: InvocationRequest, allowlist: dict[str, str]) -> tuple[str, ...]:
    unknown = sorted(set(request.provider_options) - set(allowlist))
    if unknown:
        raise ValueError(f"unsupported {request.provider} options: {', '.join(unknown)}")
    args: list[str] = []
    for key, value in request.provider_options.items():
        args.extend((allowlist[key], str(value).lower() if isinstance(value, bool) else str(value)))
    return tuple(args)
