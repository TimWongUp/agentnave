"""Resolve private-task arguments before preparing or locking a native session."""

from __future__ import annotations

import os
from collections.abc import Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from agentnave import accounts, provider_health
from agentnave.adapters import get_adapter
from agentnave.bots import same_local_path
from agentnave.host import Host
from agentnave.host_choice import host_cli_mode
from agentnave.isolated import other_active_leases, shares_cwd_tree
from agentnave.isolated.prompts import TaskIsolationInfo
from agentnave.isolated.repo import is_same_or_subpath
from agentnave.member_policy import default_model
from agentnave.members import (
    MemberFileError,
    ProviderName,
    ReviewRole,
    ReviewSlot,
    apply_member,
    apply_seat,
    data_root,
    orchestration_enabled,
    read_members,
    read_permissions,
    role_seat,
    validate_task_seat,
)
from agentnave.models import (
    RETIRED_PROVIDERS,
    InvocationRequest,
    ProviderOption,
    retired_provider_error,
)
from agentnave.orchestration_roles import IMAGE_KIND, ReviewSeat, seat_role
from agentnave.review_slots import (
    inheritance_note,
    is_legacy_review_role,
    is_review_slot,
    legacy_alias_default,
    legacy_alias_warning,
    resolve_local_slots,
    resolve_review_slot_name,
)
from agentnave.seat_fallbacks import IMAGE_HOST_CLI_REASON
from agentnave.seats import custom_seat, safe_seats
from agentnave.store import Record, TaskRecord

if TYPE_CHECKING:
    from agentnave.conversations import Conversations
    from agentnave.core import InvocationManager


READ_ONLY_APPLIED = "read-only instruction (access=read)"
PROVIDER_TASK_INSTRUCTIONS_APPLIED = "provider task instructions"


def _foreign_session_error(session_id: str, workspace: str | None) -> ValueError:
    where = f"workspace {workspace}" if workspace else "another manager session"
    return ValueError(
        f"Native session {session_id} belongs to {where} (a different manager session) and "
        "cannot be resumed across workspaces; omit session_id to start a new thread, and use "
        "forward (or read_conversation) to carry prior results"
    )


type _BindingOrder = tuple[tuple[int, int, str], tuple[int, int, str], str, int, int, str]


def _timestamp_key(raw: str | None) -> tuple[int, int, str]:
    if not raw:
        return (1, 0, "")
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        # Offsets at the year bounds overflow; such a time ranks like an unparsable one.
        delta = parsed.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    except (ValueError, OverflowError):
        return (1, 0, raw)
    us = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
    return (0, us, raw)


def _session_bindings(
    records: Iterable[Record],
    session_id: str,
    provider: ProviderName | None,
) -> list[tuple[str, _BindingOrder, str | None]]:
    bindings: list[tuple[str, _BindingOrder, str | None]] = []
    for record in records:
        state = record.state
        created_key = _timestamp_key(state.created)
        if state.kind == "task":
            for index, task in enumerate(state.tasks):
                if task.session_id == session_id and (
                    provider is None or task.provider == provider
                ):
                    order: _BindingOrder = (
                        _timestamp_key(task.time),
                        created_key,
                        state.id,
                        0,
                        index,
                        "",
                    )
                    bindings.append((task.provider, order, state.manager_session))
        elif state.kind == "show":
            by_seat = {seat.id: seat.provider for seat in state.seats}
            for seat_id, saved in state.sessions.items():
                seat_provider = by_seat.get(seat_id)
                if (
                    saved.session_id == session_id
                    and seat_provider is not None
                    and (provider is None or seat_provider == provider)
                ):
                    order = (created_key, created_key, state.id, 1, 0, seat_id)
                    bindings.append((seat_provider, order, state.manager_session))
            for r_index, saved_round in enumerate(state.rounds):
                for seat_run in saved_round.seats:
                    seat_provider = by_seat.get(seat_run.seat_id)
                    if (
                        seat_run.session_id == session_id
                        and seat_provider is not None
                        and (provider is None or seat_provider == provider)
                    ):
                        order = (
                            _timestamp_key(seat_run.finished),
                            created_key,
                            state.id,
                            1,
                            r_index + 1,
                            seat_run.seat_id,
                        )
                        bindings.append((seat_provider, order, state.manager_session))
    return bindings


def check_foreign_session(
    records: Iterable[Record],
    session_id: str,
    provider: ProviderName | None,
    manager_session: str | None,
) -> None:
    """Reject resuming a native thread unless the earliest workspace recording it matches."""
    bindings = _session_bindings(records, session_id, provider)
    if not bindings:
        return
    earliest_by_provider: dict[str, tuple[_BindingOrder, str | None]] = {}
    for bound_provider, order, owner in bindings:
        current = earliest_by_provider.get(bound_provider)
        if current is None or order < current[0]:
            earliest_by_provider[bound_provider] = (order, owner)
    if provider is not None:
        owner = earliest_by_provider[provider][1]
        if owner != manager_session:
            raise _foreign_session_error(session_id, owner)
        return
    local_providers = sorted(
        {bound_provider for bound_provider, _, owner in bindings if owner == manager_session},
        key=lambda item: earliest_by_provider[item][0],
    )
    if local_providers:
        for bound_provider in local_providers:
            owner = earliest_by_provider[bound_provider][1]
            if owner != manager_session:
                raise _foreign_session_error(session_id, owner)
        return
    _, (_, owner) = min(earliest_by_provider.items(), key=lambda item: item[1][0])
    raise _foreign_session_error(session_id, owner)


def check_session_account(
    records: Iterable[Record],
    session_id: str,
    provider: ProviderName | None,
    account: str | None,
) -> None:
    """Reject resuming a native session as an account whose configuration directory is not the
    one it was recorded in: each directory keeps its own sessions (ADR-0108)."""
    recorded: set[tuple[str, str | None]] = set()
    for record in records:
        state = record.state
        if state.kind == "task":
            recorded.update(
                (task.provider, task.account)
                for task in state.tasks
                if task.session_id == session_id
            )
        else:
            by_seat = {seat.id: seat for seat in state.seats}
            recorded.update(
                (seat.provider, seat.account)
                for seat_id, saved in state.sessions.items()
                if saved.session_id == session_id and (seat := by_seat.get(seat_id)) is not None
            )
            recorded.update(
                (seat.provider, seat.account)
                for saved_round in state.rounds
                for seat_run in saved_round.seats
                if seat_run.session_id == session_id
                and (seat := by_seat.get(seat_run.seat_id)) is not None
            )
    for bound_provider, bound_account in recorded:
        if provider is not None and bound_provider != provider:
            continue
        if not accounts.same_home(get_adapter(bound_provider), bound_account, account):
            raise ValueError(
                f"Native session {session_id} was started as "
                f"{'account ' + repr(bound_account) if bound_account else 'the default account'} "
                "and cannot be resumed as "
                f"{'account ' + repr(account) if account else 'the default account'}: each "
                "account keeps its sessions in its own configuration directory. Omit account, "
                "or start a new thread and use forward to carry prior results"
            )


def latest_session_task(
    records: Iterable[Record],
    session_id: str,
    provider: ProviderName | None,
    manager_session: str | None,
) -> TaskRecord | None:
    """Only the owning workspace's history may supply defaults, identify a provider, or resume."""
    all_records = list(records)
    check_foreign_session(all_records, session_id, provider, manager_session)
    owned = [
        (record.state, index, task)
        for record in all_records
        if record.state.kind == "task" and record.state.manager_session == manager_session
        for index, task in enumerate(record.state.tasks)
        if task.session_id == session_id
    ]
    candidates = [item for item in owned if provider is None or item[2].provider == provider]
    if not candidates:
        if owned:
            raise ValueError("A native session cannot change provider; use its original provider")
        return None
    if len({task.provider for _, _, task in candidates}) > 1:
        raise ValueError("session_id matches multiple providers; pass provider and cwd explicitly")
    return max(
        candidates,
        key=lambda item: (item[2].time, item[0].created, item[0].id, item[1]),
    )[2]


def resolve_requested_seat(
    seat: str | None, role: str | None
) -> tuple[str | None, ReviewRole | None]:
    """Resolve the requested seat name and any deprecated Review 1.0 role alias.

    When `seat` is provided, `role` is purely a display label and is never resolved as a seat.
    """
    seat_name = (seat or "").strip()
    if seat_name:
        resolved = resolve_review_slot_name(seat_name)
        if resolved is not None:
            slot, legacy = resolved
            return slot, legacy
        return seat_name, None
    role_name = (role or "").strip()
    if role_name and is_legacy_review_role(role_name):
        resolved = resolve_review_slot_name(role_name)
        assert resolved is not None
        slot, legacy = resolved
        return slot, legacy
    return None, None


def review_role(role: str | None) -> str:
    """Only legacy review role labels select a seat; new slots and orchestration names require seat."""
    name = (role or "").strip()
    if is_legacy_review_role(name):
        resolved = resolve_review_slot_name(name)
        assert resolved is not None
        return resolved[0]
    return ""


def is_image_seat(name: str | None) -> bool:
    """Whether the name is an image card of seats.json, visible to this host or not."""
    return (name or "").strip() in safe_seats().image_ids()


def uses_random_candidates(seat_name: str | None, host: Host) -> bool:
    """Whether ADR-0093 equal-weight candidate selection applies to this seat."""
    if not safe_seats().random_candidates:
        return False
    custom = custom_seat((seat_name or "").strip(), host)
    return custom is not None and custom.kind != IMAGE_KIND


def role_access(role: str | None) -> Literal["read", "write"] | None:
    """Explorers and reviewers read; Workers write."""
    name = (role or "").strip()
    if definition := seat_role(name):
        return definition.access
    return "read" if is_review_slot(name) or is_legacy_review_role(name) else None


NATIVE_FAST_WARNING = (
    "The host's own subagent takes no fast setting, so this seat runs at the host's speed there."
)


class NativeSeat(Exception):
    """The chosen seat belongs to this host's CLI, so the service can start nothing for it."""

    def __init__(
        self,
        name: str,
        seat: ReviewSeat,
        *,
        defaults_applied: list[str] | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        super().__init__(name, seat)
        self.name = name
        self.seat = seat
        self.defaults_applied = defaults_applied or []
        self.warnings = warnings or []


def _relative_subpath(child: Path, parent: Path) -> Path | None:
    """Return child relative to parent when child lies inside parent, or None."""
    candidates: list[tuple[Path, Path]] = [
        (child, parent),
        (
            Path(os.path.normcase(os.path.abspath(child))),
            Path(os.path.normcase(os.path.abspath(parent))),
        ),
    ]
    with suppress(OSError, RuntimeError):
        candidates.insert(1, (child.resolve(), parent.resolve()))
    for left, right in candidates:
        try:
            rel = left.relative_to(right)
        except ValueError:
            continue
        return rel if rel.parts else None
    return None


def _resolve_isolated_resume_cwd(
    cwd: str | None,
    *,
    explicit_cwd: bool,
    task: TaskRecord,
    session_id: str,
) -> tuple[str, str | None]:
    """Keep a managed isolated thread on its own worktree when resuming.

    - Omitting per-item cwd (including when only a batch/top-level cwd is given) inherits the
      recorded isolated cwd.
    - An explicit per-item cwd inside the same isolated worktree is kept (verified by actual
      containment in isolation_path, never trusting a symlinked task.cwd pointing outside).
    - An explicit per-item cwd that matches the recorded source/main root (or the same relative
      subdirectory under either) is corrected back to the isolated cwd with a receipt note.
    - Any other explicit directory (including another task's worktree) is refused before launch.
    """
    if not explicit_cwd or cwd is None:
        return task.cwd, None
    candidate = Path(cwd)
    if not candidate.is_absolute():
        return cwd, None
    try:
        if task.isolation_path:
            iso_root = Path(task.isolation_path)
            if is_same_or_subpath(candidate, iso_root):
                return cwd, None
            if not iso_root.exists():
                norm_candidate = Path(os.path.normcase(os.path.abspath(candidate)))
                norm_root = Path(os.path.normcase(os.path.abspath(iso_root)))
                if norm_candidate.is_relative_to(norm_root):
                    return cwd, None
        elif same_local_path(candidate, task.cwd):
            return cwd, None
        roots = [
            Path(root) for root in (task.isolation_source_root, task.isolation_main_root) if root
        ]
        rel = (
            _relative_subpath(Path(task.cwd), Path(task.isolation_path))
            if task.isolation_path
            else None
        )
        matches: list[Path] = []
        for root in roots:
            matches.append(root)
            if rel is not None:
                matches.append(root / rel)
        if any(same_local_path(candidate, expected) for expected in matches):
            return task.cwd, f"cwd (kept isolated worktree {task.isolation_id})"
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot resolve cwd {cwd!r}: {exc}") from exc
    raise ValueError(
        f"session_id {session_id!r} belongs to isolated cwd {task.cwd!r}, not {cwd!r}; "
        "omit cwd to resume in its isolated worktree, or omit session_id to start a new thread"
    )


@dataclass
class StartArguments:
    provider: ProviderName | None
    cwd: str | None
    role: str | None
    seat: str | None  # a catalog seat, review slot, or one of the user's own seats
    access: Literal["read", "write"] | None
    defaults: list[str] = field(default_factory=lambda: [])
    warnings: list[str] = field(default_factory=lambda: [])
    review_notes: list[str] = field(default_factory=lambda: [])
    # Effort and speed kept from the thread's last run, which the start receipt names.
    kept_notes: list[str] = field(default_factory=lambda: [])
    # Model, effort and speed the resumed thread last ran with; see apply_history.
    history: dict[str, ProviderOption] = field(default_factory=lambda: {})
    selected: ReviewSeat | None = None
    resumed_task: TaskRecord | None = None
    account: str | None = None  # a registered account of the provider; None: the default one
    explicit_model: bool = False
    explicit_profile: bool = False

    def inherit(
        self,
        task: TaskRecord,
        *,
        session_id: str | None = None,
        explicit_cwd: bool = True,
    ) -> None:
        if task.provider in RETIRED_PROVIDERS:
            raise retired_provider_error(task.provider)
        self.provider = self._inherited(
            self.provider, cast(ProviderName, task.provider), "provider"
        )
        # The thread's session lives in its account's directory, so it keeps that account.
        self.account = self._inherited(self.account, task.account, "account")
        if task.isolation_id is not None and session_id is not None:
            resolved_cwd, note = _resolve_isolated_resume_cwd(
                self.cwd,
                explicit_cwd=explicit_cwd,
                task=task,
                session_id=session_id,
            )
            self.cwd = resolved_cwd
            if note is not None:
                self.defaults.append(note)
                self.kept_notes.append(note)
            elif not explicit_cwd:
                self.defaults.append("cwd (session_id history)")
        else:
            self.cwd = self._inherited(self.cwd, task.cwd, "cwd")
        role = (self.role or "").strip()
        self.role = self._inherited(self.role, task.role, "role")
        # A new role is a new duty: the old seat would otherwise outrank it. Blank only clears the label.
        explicit_seat_name, _ = resolve_requested_seat(self.seat, role or None)
        same_seat = explicit_seat_name is None or explicit_seat_name == (task.seat or "").strip()
        if self.seat is not None or role in ("", task.role):
            self.seat = self._inherited(self.seat, task.seat, "seat")
        if task.acp_profile:
            self.history["profile"] = task.acp_profile
        if task.model:
            self.history["model"] = task.model
        if task.effort:
            self.history["effort"] = task.effort
        if task.fast is not None:
            self.history["fast"] = task.fast
        if task.explicit_model and same_seat:
            self.explicit_model = True

    def apply_history(
        self, options: dict[str, ProviderOption], seat: ReviewSeat | None, host: Host
    ) -> dict[str, ProviderOption]:
        """Keep a resumed thread on its last model, ACP profile, effort and speed unless the caller
        or a seat chose others.

        Otherwise a resume without options falls back to the App or CLI default model/profile,
        which may target a different CLI or costlier model than the thread was started with. The
        effort and speed belong to the model they ran with, so a thread moved to another one drops
        them; one that never named a model keeps them until something names one.
        """
        result = dict(options)
        if (
            "profile" in self.history
            and not self.explicit_profile
            and result.get("profile") != self.history["profile"]
        ):
            result["profile"] = self.history["profile"]
            self.defaults.append("profile (session_id history)")
        last = self.history.get("model")
        named = "model" in result
        if named:
            if result["model"] != last:
                return result
        elif last is not None:
            result["model"] = last
            self.defaults.append("model (session_id history)")
        elif self._app_names_model(host):
            return result
        for key in ("effort", "fast"):
            if key not in self.history or key in result:
                continue
            # A seat's own switch decides the speed of its threads; see keep_fast_off.
            if key == "fast" and named and seat is not None and seat.provider == self.provider:
                continue
            result[key] = self.history[key]
            self._note_kept(key)
        return result

    def _note_kept(self, key: str) -> None:
        note = f"{key} (session_id history)"
        self.defaults.append(note)
        self.kept_notes.append(note)

    def _app_names_model(self, host: Host) -> bool:
        """Whether apply_task_defaults will name a model for a thread that has none."""
        document = read_members()
        return (
            document is not None
            and self.provider is not None
            and not orchestration_enabled(host)
            and default_model(document, "task", self.provider) is not None
        )

    def keep_fast_off(
        self, options: Mapping[str, ProviderOption] | None, seat: ReviewSeat | None
    ) -> dict[str, ProviderOption]:
        """A resumed thread whose user turned fast off stays off: its seat does not turn it back
        on (ADR-0171). Only an explicit choice records False, so nothing else is held back."""
        result = dict(options or {})
        if (
            seat is not None
            and self.history.get("fast") is False
            and "fast" not in result
            and result.get("model", seat.model) == self.history.get("model")
        ):
            result["fast"] = False
            self._note_kept("fast")
        return result

    def _inherited[T](self, explicit: T | None, saved: T | None, key: str) -> T | None:
        if explicit is not None or saved is None:
            return explicit
        self.defaults.append(f"{key} (session_id history)")
        return saved

    def _record_review_inheritance(self, slot: ReviewSlot) -> None:
        try:
            slot_cfg = resolve_local_slots()[slot]
        except MemberFileError:
            return
        if slot_cfg.seat is not None and (note := inheritance_note(slot, slot_cfg.inherited_from)):
            self.defaults.append(note)
            self.review_notes.append(note)

    def resolve_seat(
        self,
        host: Host,
        provider_options: Mapping[str, ProviderOption] | None = None,
        *,
        allow_native_subagent: bool = True,
    ) -> None:
        resolved_name, legacy_alias = resolve_requested_seat(self.seat, self.role)
        if resolved_name is not None and not is_review_slot(resolved_name):
            validate_task_seat(
                resolved_name,
                host,
                inherited="seat (session_id history)" in self.defaults,
                previous_seat=self.resumed_task.seat if self.resumed_task else None,
            )
        if legacy_alias is not None:
            assert resolved_name is not None
            canonical = cast(ReviewSlot, resolved_name)
            alias_default = legacy_alias_default(legacy_alias, canonical)
            self.defaults.append(alias_default)
            self.review_notes.append(alias_default)
            self.warnings.append(legacy_alias_warning(legacy_alias, canonical))
            self.seat = canonical
        elif self.seat is not None and is_review_slot(self.seat):
            self.seat = resolved_name
        name = resolved_name or ""
        seat: ReviewSeat | None = None
        if self.provider is None:
            if not name:
                raise ValueError(
                    "Pass provider, or seat (task seat or review-main/review-quick/review-verify) "
                    "to select an App seat"
                )
            seat = self.selected or role_seat(name, host, required=True)
            assert seat is not None
            if is_review_slot(name):
                self._record_review_inheritance(cast(ReviewSlot, name))
            self.provider = seat.provider
            self.defaults.append(f"provider ({name} seat)")
            if self.account is None and seat.account is not None:
                self.account = seat.account
                self.defaults.append(f"account ({name} seat)")
        elif name:
            chosen = effective_seat(self, name, host)
            if chosen is not None and chosen.provider == self.provider:
                if is_review_slot(name) and "model" not in (provider_options or {}):
                    self._record_review_inheritance(cast(ReviewSlot, name))
                if self.account is None and self.resumed_task is None and chosen.account:
                    # The seat's account goes with its CLI unless the caller named one; settled
                    # before telling whether the seat is the host's own account.
                    self.account = chosen.account
                    self.defaults.append(f"account ({name.strip()} seat)")
        custom = custom_seat(name, host)
        image = is_image_seat(name)
        if image and self.access == "read":
            raise ValueError(f"Image generation seat {name!r} requires access='write'.")
        if is_review_slot(name) and self.access == "write":
            raise ValueError(f"Review slot {name!r} is read-only.")
        implied = custom.access if custom is not None else "write" if image else role_access(name)
        if implied is not None and self.access is None:
            self.access = implied
            self.defaults.append(f"access ({name} seat)")
        accounts.check_choice(self.provider, self.account)
        own = accounts.is_host_account(host, self.provider, self.account)
        if image and own:
            raise ValueError(IMAGE_HOST_CLI_REASON)
        choice = host_cli_mode(host)
        if allow_native_subagent and seat is not None and own and choice == "subagent":
            options, _ = apply_seat(seat, seat.provider, provider_options or {})
            model = options.get("model", seat.model)
            effort = options.get("effort", "")
            if not isinstance(model, str) or not model.strip():
                raise ValueError("model must be a non-empty string")
            if not isinstance(effort, str):
                raise ValueError("effort must be a string")
            if model != seat.model:
                # A named model stays within the CLI's pool, as it would for a started task.
                from agentnave.member_policy import check_cli_model

                document = read_members()
                check_cli_model(
                    document.clis.get(seat.provider) if document else None, seat.provider, model
                )
            provider_health.check(data_root(), [(seat.provider, self.account, model)])
            if options.get("fast") is True:
                self.warnings.append(NATIVE_FAST_WARNING)
            raise NativeSeat(
                name,
                ReviewSeat(
                    provider=seat.provider, model=model, effort=effort, account=self.account
                ),
                defaults_applied=self.review_notes,
                warnings=self.warnings,
            )
        if own and choice == "skip":
            raise ValueError("CLI is the host's own CLI")


def reject_foreign_seat(
    explicit_seat: str | None, provider: ProviderName | None, task: TaskRecord | None, host: Host
) -> None:
    """A resumed native session keeps its CLI, so another CLI's seat would be a false record."""
    name = (explicit_seat or "").strip()
    if resolved := resolve_review_slot_name(name):
        name = resolved[0]
    if not name or provider is None:
        return
    resumed_seat = (task.seat or "").strip() if task is not None else ""
    if name == resumed_seat:
        return
    if not is_review_slot(name):
        validate_task_seat(name, host)
    seat = role_seat(name, host)
    if seat is None or seat.provider == provider:
        return
    raise ValueError(
        f"{name} seat runs on {seat.provider}, but the resumed native session runs on {provider}: "
        "a native session cannot switch to a seat of another CLI, and keeping the thread's model "
        f"would record a seat that never ran. Omit seat to keep the thread's seat, choose a seat "
        f"of {provider}, or omit session_id to start a new thread with {name} and hand the work over."
    )


def resolve_start(
    arguments: StartArguments,
    conversations: Conversations,
    host: Host,
    session_id: str | None,
    manager_session_id: str | None,
    provider_options: Mapping[str, ProviderOption] | None = None,
    *,
    allow_native_subagent: bool = True,
    explicit_cwd: bool = True,
    swarm_role: Literal["worker", "sub_boss"] | None = None,
) -> StartArguments:
    explicit_seat = arguments.seat
    if session_id is not None:
        task = conversations.resume_task(
            session_id,
            arguments.provider,
            manager_session_id,
        )
        if task is not None:
            if task.bot is not None:
                raise ValueError(
                    f"session_id {session_id!r} belongs to specialist {task.bot!r} and cannot be "
                    f"resumed via start_agent; use start_bot(bot={task.bot!r}, session_id={session_id!r}) "
                    "or omit session_id to start a separate normal thread"
                )
            arguments.resumed_task = task
            arguments.inherit(task, session_id=session_id, explicit_cwd=explicit_cwd)
            effective_sub_boss = (not allow_native_subagent) or (
                swarm_role is None and task.swarm_role == "sub_boss"
            )
            if effective_sub_boss:
                allow_native_subagent = False
            # Never let a writable seat default silently escalate a read-only sub_boss
            # (whether inheriting sub_boss or explicitly downgrading to worker).
            if task.swarm_role == "sub_boss" and task.access == "read" and arguments.access is None:
                arguments.access = "read"
                note = "access (kept read-only sub_boss)"
                arguments.defaults.append(note)
                arguments.kept_notes.append(note)
        elif arguments.provider is None or arguments.cwd is None:
            raise ValueError("Unknown session_id; pass provider and cwd explicitly")
    if arguments.cwd is None:
        raise ValueError("cwd is required for a new task; pass an absolute existing directory")
    if session_id is not None:
        reject_foreign_seat(explicit_seat, arguments.provider, arguments.resumed_task, host)
        check_session_account(
            conversations.session_records(session_id),
            session_id,
            arguments.provider,
            arguments.account,
        )
    arguments.resolve_seat(host, provider_options, allow_native_subagent=allow_native_subagent)
    if arguments.access == "read":
        arguments.defaults.append(READ_ONLY_APPLIED)
    return arguments


def effective_seat(
    arguments: StartArguments, seat_name: str | None, host: Host
) -> ReviewSeat | None:
    """Seat settings to apply: keep the drawn candidate when resuming the same randomized seat."""
    if arguments.selected is not None:
        return arguments.selected
    configured = role_seat(seat_name, host)
    resumed_seat = arguments.resumed_task.seat if arguments.resumed_task is not None else None
    if (
        configured is not None
        and bool(seat_name)
        and resumed_seat is not None
        and seat_name.strip() == resumed_seat.strip()
        and "model" in arguments.history
        and uses_random_candidates(seat_name, host)
    ):
        default_acp: str | None = None
        if arguments.provider == "acp":
            from agentnave.acp_profiles import resolve_acp_profile

            try:
                resolved = resolve_acp_profile(None)
                default_acp = resolved.id if resolved is not None else None
            except ValueError:
                default_acp = None
        return next(
            (
                c.alone()
                for c in [configured, *configured.fallbacks]
                if (
                    c.provider,
                    c.account,
                    c.model,
                    (c.acp_profile if c.acp_profile is not None else default_acp)
                    if c.provider == "acp"
                    else c.acp_profile,
                )
                == (
                    arguments.provider,
                    arguments.account,
                    arguments.history["model"],
                    arguments.history.get("profile"),
                )
            ),
            configured,
        )
    return configured


def seat_for_resume_apply(
    seat: ReviewSeat | None,
    provider: ProviderName,
    arguments: StartArguments,
    resumed: bool,
) -> ReviewSeat | None:
    """Skip applying a seat's current model/effort when resuming an ACP thread on another profile."""
    if (
        resumed
        and provider == "acp"
        and not arguments.explicit_profile
        and "profile" in arguments.history
        and seat is not None
        and seat.provider == "acp"
    ):
        from agentnave.acp_profiles import resolve_acp_profile

        seat_profile = seat.acp_profile
        if seat_profile is None:
            try:
                resolved_seat = resolve_acp_profile(None)
                seat_profile = resolved_seat.id if resolved_seat is not None else None
            except ValueError:
                seat_profile = None
        if seat_profile != arguments.history["profile"]:
            return None
    return seat


def apply_task_defaults(
    provider: ProviderName,
    seat_name: str | None,
    options: dict[str, ProviderOption],
    seat_applied: list[str],
    excluded: frozenset[str],
    host: Host,
    selected: ReviewSeat | None = None,
    account: str | None = None,
) -> tuple[dict[str, ProviderOption], list[str]]:
    selected = selected or role_seat(seat_name, host)
    options, applied = apply_member(
        read_members(),
        "task",
        provider,
        options,
        accounts.without_host_cli(excluded, host, provider, account),
        permissions=read_permissions(),
        seat=frozenset(seat_applied),
        scenario=not orchestration_enabled(host),
        seat_selected=selected is not None and selected.provider == provider,
    )
    if seat_applied:
        applied = [f"{(seat_name or '').strip()} seat", *seat_applied, *applied]
    return options, applied


def add_write_warning(
    warnings: list[str],
    manager: InvocationManager,
    request: InvocationRequest,
    invocation_id: str,
    access: Literal["read", "write"] | None,
    *,
    isolation: TaskIsolationInfo | None = None,
    own_lease_paths: Collection[Path] = (),
) -> None:
    if access == "read":
        return
    sharing = [
        listing.invocation_id
        for listing in manager.list_invocations()
        if listing.status is None
        and not listing.read_only
        and shares_cwd_tree(listing.cwd, request.cwd)
        and listing.invocation_id != invocation_id
    ]
    if sharing:
        warnings.append(
            f"{len(sharing)} other CLI run(s) active in this cwd ({', '.join(sharing)}); "
            "parallel writers need separate worktrees. Declare access=read for read-only work."
        )
    if isolation is not None:
        try:
            external = other_active_leases(
                isolation.repo_common_dir,
                isolation.id,
                exclude_paths=own_lease_paths,
            )
        except (OSError, ValueError) as exc:
            warnings.append(
                f"Could not check other processes' active leases in isolated directory "
                f"{isolation.id}: {exc}; parallel writers need separate worktrees."
            )
            return
        if external > 0:
            warnings.append(
                f"{external} active lease(s) held by another process in isolated directory "
                f"{isolation.id}; parallel writers need separate worktrees. "
                "Declare access=read for read-only work."
            )
