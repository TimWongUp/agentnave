"""Best-effort, CLI, account and model circuit breaker for recent account blockers."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

from agentnave import accounts
from agentnave.background_tasks import BACKGROUND_TASKS_PENDING
from agentnave.locks import lock_file, release_and_remove
from agentnave.models import InvocationResult, InvocationStatus
from agentnave.read_snapshot import read_utf8, shared
from agentnave.store import write_file

type Code = Literal["auth", "billing", "quota"]


class Health(TypedDict):
    # "frozen" is the user's own stop, set by set_provider_cooldown; the others are observed.
    code: Code | Literal["frozen"]
    until: str | None
    reset: NotRequired[str]
    # A freeze that covers every account of the CLI, not only the one asked about.
    all_accounts: NotRequired[bool]


_MAX_TTL = timedelta(days=8)
# A quota failure that names no reset time cools its model down for this long.
_QUOTA_GUESS = timedelta(hours=1)
_PRIORITY = {"quota": 0, "billing": 1, "auth": 2}
_CODES: dict[str, Code] = {
    "authentication_failed": "auth",
    "invalid_api_key": "auth",
    "billing_error": "billing",
    "insufficient_quota": "quota",
}
_TEXT: dict[Code, tuple[str, ...]] = {
    "auth": (
        "not logged in",
        "authentication failed",
        "401 unauthorized",
        "invalid api key",
        "no api key",
        "login required",
        "please use /login",
        "sign in to your account",
    ),
    "billing": (
        "billing",
        "payment required",
        "credit card",
        "insufficient funds",
        "insufficient balance",
    ),
    "quota": (
        "usage limit",
        "quota",
        "limit reached",
        "limit exceeded",
        "weekly limit",
        "5-hour limit",
        "monthly limit",
        "out of credits",
        "you've hit your limit",
    ),
}


def _root(root: Path | None) -> Path:
    # members also reads health; defer its data-root helper to avoid an import cycle.
    from agentnave.members import data_root

    return root if root is not None else data_root()


def _read(path: Path, *, snapshot: bool = False) -> dict[str, Any] | None:
    """snapshot: share the read within a selection request; writers under the lock read fresh."""
    try:
        document = json.loads(shared(path, read_utf8) if snapshot else read_utf8(path))
        return cast(dict[str, Any], document) if isinstance(document, dict) else None
    except (OSError, ValueError):
        return None


def _entry(item: object, now: datetime) -> Health | None:
    if not isinstance(item, dict):
        return None
    item = cast(dict[str, Any], item)
    code, until = item.get("code"), item.get("until")
    if code == "auth" and until is None:
        return {"code": "auth", "until": None}
    if not isinstance(code, str) or code not in _PRIORITY or not isinstance(until, str):
        return None
    try:
        end = datetime.fromisoformat(until)
        if end.tzinfo is None or not now < end <= now + _MAX_TTL:
            return None
    except ValueError:
        return None
    result: Health = {"code": cast(Code, code), "until": until}
    if code == "quota" and isinstance(item.get("reset"), str):
        try:
            parsed_reset = datetime.fromisoformat(item["reset"])
            if parsed_reset.tzinfo is not None:
                result["reset"] = item["reset"]
        except ValueError:
            pass
    return result


# Active records by (provider, account, model): account None is the default account; the model
# is None for a whole account, a model, or "\0group:<group>" for a quota group. A user freeze has
# the model "\0frozen:<model>", with ANY for every account or every model.
type Key = tuple[str, str | None, str | None]

ANY = "*"
_FREEZE = "\0frozen:"
# User freezes, kept under the top-level "frozen" as provider -> account -> model -> end time, so
# nothing that edits the observed records under "providers" can touch them, an older service's
# or tray's writes included (ADR-0081).
_FROZEN = "frozen"


def _moment(raw: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    return moment if moment is not None and moment.tzinfo is not None else None


def _items(table: object) -> Iterable[tuple[str, Any]]:
    return cast(dict[str, Any], table).items() if isinstance(table, dict) else ()


def _live_freezes(document: dict[str, Any], now: datetime) -> dict[tuple[str, str, str], str]:
    """The end time of each running freeze by (provider, account, model). `freeze` limits how far
    ahead an end is; checking it again here would drop a freeze whenever the clock steps back."""
    return {
        (provider, account, model): until
        for provider, levels in _items(document.get(_FROZEN))
        for account, level in _items(levels)
        for model, until in _items(level)
        if (end := _moment(until)) is not None and now < end
    }


def record_name(target: str) -> str:
    """The model or quota group a record's key names."""
    return target.removeprefix("\0group:").removeprefix(_FREEZE)


def _level(
    item: dict[str, Any], provider: str, account: str | None, now: datetime
) -> dict[Key, Health]:
    """One account's records: the provider object itself for the default account, or the
    object under its `accounts.<id>`."""
    result: dict[Key, Health] = {}
    # Version 1 previously stored a single CLI-wide record.
    if legacy := _entry(item, now):
        result[provider, account, None] = legacy
    if default := _entry(item.get("default"), now):
        result[provider, account, None] = default
    models = item.get("models")
    if isinstance(models, dict):
        for model, value in cast(dict[str, object], models).items():
            if model and (health := _entry(value, now)):
                result[provider, account, model] = health
    groups = item.get("groups")
    if isinstance(groups, dict):
        for group, value in cast(dict[str, object], groups).items():
            if group and (health := _entry(value, now)):
                result[provider, account, "\0group:" + group] = health
    return result


def _active(document: dict[str, Any] | None, now: datetime) -> dict[Key, Health]:
    if document is None or type(document.get("version")) is not int:
        return {}
    if document["version"] != 1 or not isinstance(document.get("providers"), dict):
        return {}
    result: dict[Key, Health] = {}
    for provider, item in cast(dict[str, Any], document["providers"]).items():
        if not provider or not isinstance(item, dict):
            continue
        item = cast(dict[str, Any], item)
        result.update(_level(item, provider, None, now))
        named = item.get("accounts")
        if isinstance(named, dict):
            for account, level in cast(dict[str, object], named).items():
                if account and isinstance(level, dict):
                    result.update(_level(cast(dict[str, Any], level), provider, account, now))
    for (provider, account, model), until in _live_freezes(document, now).items():
        entry: Health = {"code": "frozen", "until": until}
        if account == ANY:
            entry["all_accounts"] = True
        result[provider, account, _FREEZE + model] = entry
    return result


def active(root: Path | None = None) -> dict[Key, Health]:
    return _active(_read(_root(root) / "provider-health.json", snapshot=True), datetime.now(UTC))


def matching(
    health: Mapping[Key, Health], provider: str, model: str | None, account: str | None = None
) -> tuple[str | None, Health] | None:
    """The record that cools this account's model down, and what it names (None: the account).

    A user freeze comes first. A clean account is also cooled by its original's quota records
    (ADR-0144)."""
    if (stopped := frozen(health, provider, model, account)) is not None:
        return stopped
    if (found := _matching(health, provider, model, account)) is not None:
        return found
    original = accounts.quota_account(provider, account)
    if original != account:
        return _matching(health, provider, model, original, quota_only=True)
    return None


def frozen(
    health: Mapping[Key, Health], provider: str, model: str | None, account: str | None = None
) -> tuple[str | None, Health] | None:
    """The user freeze that stops this account's model longest, and the model it names, if any."""
    names = (ANY, *_spellings(provider, model)) if model else (ANY,)
    found = [
        (None if name == ANY else name, entry)
        for owner in ((ANY,) if account is None else (ANY, account))
        for name in names
        if (entry := health.get((provider, owner, _FREEZE + name))) is not None
    ]
    return max(found, key=lambda item: cast(datetime, _moment(item[1]["until"])), default=None)


def _spellings(provider: str, model: str) -> tuple[str, ...]:
    from agentnave.adapters import get_adapter

    try:
        return get_adapter(provider).model_spellings(model)
    except ValueError:
        return (model,)


def _matching(
    health: Mapping[Key, Health],
    provider: str,
    model: str | None,
    account: str | None,
    *,
    quota_only: bool = False,
) -> tuple[str | None, Health] | None:
    group = quota_group(provider, model) if model else None
    for key, named in (
        ((provider, account, None), None),
        ((provider, account, "\0group:" + group) if group else None, group),
        ((provider, account, model) if model else None, model),
    ):
        entry = health.get(key) if key is not None else None
        if entry is not None and (not quota_only or entry["code"] == "quota"):
            return named, entry
    return None


def quota_group(provider: str, model: str) -> str | None:
    from agentnave.adapters import get_adapter

    try:
        return get_adapter(provider).quota_group(model)
    except ValueError:
        return None


# 配额阻断时给 boss 的去向：先在同 CLI 其他未冷却额度组的模型上原位续接，再考虑跨 CLI 交接。
QUOTA_RESUME_HINT = (
    "If this CLI has another model in a quota group that is not cooling down, cancel and resume "
    "the same session_id with provider_options.model set to it "
    "(see agn-manager references/models.md); otherwise hand the work over to another CLI."
)

_MAX_SAME_CLI_ALTERNATIVES = 6


def same_cli_alternatives(
    root: Path | None,
    provider: str,
    account: str | None,
    blocked_model: str | None = None,
    *,
    health: Mapping[Key, Health] | None = None,
) -> list[str]:
    """Configured models of the same CLI/account not cooling down or quota-blocked (ADR-0151 §4)."""
    from agentnave import quota_snapshot
    from agentnave.member_policy import cli_confirmed, model_pool, saved_as
    from agentnave.members import MemberFileError, read_members

    try:
        document = read_members()
    except MemberFileError:
        return []
    if document is None:
        return []
    provider_name = cast(Any, provider)
    cli = document.clis.get(provider_name)
    if cli is None or not cli_confirmed(document, provider_name):
        return []
    selection = document.modes.get("task", {}).get(provider_name) or document.modes.get(
        "discussion", {}
    ).get(provider_name)
    pool = model_pool(cli, selection)
    candidates: list[tuple[str, str | None]] = []
    for candidate, cfg in cli.models.items():
        if pool is not None and saved_as(provider, candidate, pool) is None:
            continue
        effort = cfg.effort if "effort" in cfg.model_fields_set and cfg.effort else None
        candidates.append((candidate, effort))
    if pool:
        seen = {name for name, _ in candidates}
        for candidate in pool:
            if candidate not in seen and saved_as(provider, candidate, seen) is None:
                candidates.append((candidate, None))
                seen.add(candidate)
    if not candidates:
        return []
    base = _root(root)
    active_health = health if health is not None else active(base)
    if matching(active_health, provider, None, account) is not None:
        return []
    blocked_group = quota_group(provider, blocked_model) if blocked_model else None
    found: list[str] = []
    for candidate, effort in candidates:
        if candidate == blocked_model:
            continue
        if blocked_group is not None and quota_group(provider, candidate) == blocked_group:
            continue
        if matching(active_health, provider, candidate, account) is not None:
            continue
        if quota_snapshot.blocking(base, provider, account, candidate) is not None:
            continue
        found.append(f"{candidate} (effort={effort})" if effort else candidate)
        if len(found) >= _MAX_SAME_CLI_ALTERNATIVES:
            break
    return found


def blocker_hint(
    code: str,
    *,
    root: Path | None = None,
    provider: str | None = None,
    account: str | None = None,
    model: str | None = None,
) -> str:
    """The quota hint for a blocker known only by its code, with a leading space; else empty."""
    if classify(InvocationStatus.BLOCKED, code, None, [code]) == "quota":
        return quota_hint(root, provider, account, model)
    return ""


def quota_hint(
    root: Path | None, provider: str | None, account: str | None, model: str | None
) -> str:
    hint = " " + QUOTA_RESUME_HINT
    if provider is not None:
        alts = same_cli_alternatives(root, provider, account, model)
        if alts:
            hint += f" Same-CLI alternatives: {', '.join(alts)}."
    return hint


def reason(
    provider: str,
    health: Health,
    model: str | None = None,
    *,
    resume: bool = False,
    account: str | None = None,
    root: Path | None = None,
    health_map: Mapping[Key, Health] | None = None,
    blocked_model: str | None = None,
) -> str:
    if health["code"] == "frozen":
        return _frozen_reason(provider, health, model, account, resume=resume)
    target = (
        f"{provider} CLI"
        + (f" account {account}" if account else "")
        + (f" model {model}" if model else "")
    )
    duration = f"until {health['until']}" if health["until"] else "until cleared"
    # 续接的是原生会话：换 CLI 会丢上下文，所以不指向 list_members 的跨 CLI replacement。
    if resume:
        alts = (
            same_cli_alternatives(
                root, provider, account, blocked_model or model, health=health_map
            )
            if health["code"] == "quota" and (root is not None or health_map is not None)
            else []
        )
        alt_note = f" Same-CLI alternatives: {', '.join(alts)}." if alts else ""
        next_step = (
            "To keep this thread's context, resume the same session_id with provider_options.model "
            "set to another model of this CLI that is not cooling down (models in the same quota "
            f"group cool down together; see agn-manager references/models.md).{alt_note} "
            "If none is available, hand the work over to another CLI. "
        )
    else:
        next_step = "See list_members for a replacement. "
    return (
        f"{target} recently reported {health['code']}; cooling down {duration}. "
        f"{next_step}The user can clear it in App, or ask you to call clear_provider_cooldown."
    )


def freeze_target(provider: str, account: str | None, model: str | None) -> str:
    return (
        f"{provider} CLI "
        + (f"account {account}" if account else "(all accounts)")
        + (f" model {model}" if model else "")
    )


def _frozen_reason(
    provider: str, health: Health, model: str | None, account: str | None, *, resume: bool
) -> str:
    owner = None if health.get("all_accounts") else account
    if resume:
        next_step = (
            "To keep this thread's context, "
            + (
                "resume the same session_id with provider_options.model set to another model of "
                "this CLI that is not frozen, or wait until then"
                if model
                else "wait until then"
            )
            + "; otherwise hand the work over to another CLI. "
        )
    else:
        next_step = "See list_members for a replacement. "
    scope = ", ".join(
        f"{name}={value!r}"
        for name, value in (("provider", provider), ("model", model), ("account", owner))
        if value
    )
    return (
        f"{freeze_target(provider, owner, model)} is frozen by the user until {health['until']} "
        f"and resumes automatically then; this is not a quota or sign-in failure. {next_step}"
        "The user can lift it earlier in App, or ask you to call "
        f"clear_provider_cooldown({scope})."
    )


def model_option(options: dict[str, Any] | Any) -> str | None:
    model = options.get("model")
    return model if isinstance(model, str) and model else None


def check(
    root: Path, targets: Iterable[tuple[str, str | None, str | None]], *, resume: bool = False
) -> None:
    """Refuse a dispatch to a cooling target: (provider, account, model) each."""
    health = active(root)
    for provider, account, model in targets:
        if match := matching(health, provider, model, account):
            raise ValueError(
                reason(
                    provider,
                    match[1],
                    match[0],
                    resume=resume,
                    account=account,
                    root=root,
                    health_map=health,
                    blocked_model=model,
                )
            )


def check_frozen(
    root: Path, provider: str, account: str | None, model: str | None, *, resume: bool = False
) -> None:
    """Refuse to start work that was accepted before the user froze its target."""
    if match := frozen(active(root), provider, model, account):
        raise ValueError(reason(provider, match[1], match[0], resume=resume, account=account))


def record(
    root: Path | None,
    provider: str,
    code: Code,
    model: str | None = None,
    reset: datetime | None = None,
    *,
    account: str | None = None,
) -> None:
    # A named account is one login: when it fails to authenticate, no model of it can run.
    # The default account may route models to different providers, so it keeps its per-model
    # records (ADR-0081).
    if code == "auth" and account is not None:
        model = None
    # A clean account spends its original's quota, so a quota stop is the original's (ADR-0144).
    if code == "quota":
        account = accounts.quota_account(provider, account)
    _update(_root(root), provider, account, code, model, reset)


def clear(
    root: Path | None,
    provider: str,
    model: str | None = None,
    *,
    all_models: bool = True,
    account: str | None = None,
) -> bool:
    """Clear records of one account (the default one unless named); with no model, all of them.
    A clean account spends its original's quota, so the original's quota records go with it; the
    original's own login and billing records stay."""
    original = accounts.quota_account(provider, account)
    return any(
        [
            _update(
                _root(root),
                provider,
                target,
                None,
                model,
                None,
                all_models=all_models and model is None,
                quota_only=target != account,
            )
            for target in dict.fromkeys((account, original))
        ]
    )


# When clear_provider_cooldown last ran for an account: snapshot blocks the tray checked before it
# are ignored (ADR-0150). Kept under the top-level "quota_cleared" as provider -> account ("" for
# the default) -> model ("" for all of them) -> time.
_CLEARED = "quota_cleared"
_CLEARED_KEPT = timedelta(days=31)


def quota_cleared(
    root: Path | None, provider: str, account: str | None, model: str | None
) -> datetime | None:
    """The latest clear that covers this account's model, if one was recorded."""
    document = _read(_root(root) / "provider-health.json", snapshot=True)
    table = document.get(_CLEARED) if document is not None else None
    levels = cast(dict[str, Any], table).get(provider) if isinstance(table, dict) else None
    level = cast(dict[str, Any], levels).get(account or "") if isinstance(levels, dict) else None
    if not isinstance(level, dict):
        return None
    level = cast(dict[str, Any], level)
    found: list[datetime] = []
    for key in ("", model) if model else ("",):
        raw = level.get(key)
        if not isinstance(raw, str):
            continue
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            continue
        if moment.tzinfo is not None:
            found.append(moment)
    return max(found) if found else None


def mark_quota_cleared(
    root: Path | None, provider: str, model: str | None = None, *, account: str | None = None
) -> bool:
    """Record a clear of this account's quota (its original's for a clean one); False when the
    health file could not be written."""
    owner = accounts.quota_account(provider, account)

    def edit(document: dict[str, Any]) -> None:
        now = datetime.now(UTC)
        kept: dict[str, Any] = {}
        for name, levels in _items(document.get(_CLEARED)):
            for key, level in _items(levels):
                for target, at in _items(level):
                    with suppress(TypeError, ValueError):
                        if now - datetime.fromisoformat(at) < _CLEARED_KEPT:
                            kept.setdefault(name, {}).setdefault(key, {})[target] = at
        kept.setdefault(provider, {}).setdefault(owner or "", {})[model or ""] = _stamp(now)
        document[_CLEARED] = kept

    return _edit_document(_root(root), edit)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _locked(root: Path, write: Callable[[Path], bool]) -> bool:
    """Run `write` on the health file under its lock; False when it is busy or cannot be written."""
    lock_path = root / "locks" / "provider-health.lock"
    try:
        lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = lock_file(lock_path, "Provider health is busy")
    except (OSError, ValueError):
        return False
    try:
        return write(root / "provider-health.json")
    except OSError:
        return False
    finally:
        with suppress(OSError):
            release_and_remove(handle, lock_path)


def _edit_document(root: Path, edit: Callable[[dict[str, Any]], None]) -> bool:
    """Rewrite the health file under its lock; False when it could not be written."""

    def write(path: Path) -> bool:
        document = _read(path)
        if document is None:
            if path.exists():
                return False
            document = cast(dict[str, Any], {"version": 1, "providers": {}})
        if type(document.get("version")) is not int or document["version"] != 1:
            return False
        if not isinstance(document.get("providers"), dict):
            return False  # `active` reads nothing from such a file, so an edit would not hold.
        edit(document)
        write_file(path, json.dumps(document).encode())
        return True

    return _locked(root, write)


def _set_freezes(document: dict[str, Any], freezes: Mapping[tuple[str, str, str], str]) -> None:
    table: dict[str, dict[str, dict[str, str]]] = {}
    for (provider, account, model), until in freezes.items():
        table.setdefault(provider, {}).setdefault(account, {})[model] = until
    if table:
        document[_FROZEN] = table
    else:
        document.pop(_FROZEN, None)


def check_model(provider: str, model: str | None) -> None:
    """Refuse a model name that would stand for every model in the file."""
    if model and ANY in _spellings(provider, model):
        raise ValueError(f"{model!r} is not a model id; omit model to mean every model")


def freeze(
    root: Path | None,
    provider: str,
    until: datetime,
    model: str | None = None,
    *,
    account: str | None = None,
) -> str | None:
    """Stop new work on one account, or on every account when none is named, until a time the user
    chose; a repeat replaces the earlier end. Returns the saved end, or None when the file could
    not be written. Raises ValueError for a time that cannot be kept."""
    now = datetime.now(UTC)
    if until.tzinfo is None:
        raise ValueError("until needs a time zone, for example 2026-01-31T18:00:00+08:00")
    if until <= now:
        raise ValueError(f"until {until.isoformat()} is not in the future (now {_stamp(now)})")
    if until > now + _MAX_TTL:
        raise ValueError(
            f"until {until.isoformat()} is more than {_MAX_TTL.days} days away; the latest "
            f"possible time is {_stamp(now + _MAX_TTL)}"
        )
    check_model(provider, model)
    end = _stamp(until)

    def edit(document: dict[str, Any]) -> None:
        freezes = _live_freezes(document, now)
        for name in _spellings(provider, model) if model else (ANY,):
            freezes.pop((provider, account or ANY, name), None)
        freezes[provider, account or ANY, model or ANY] = end
        _set_freezes(document, freezes)

    return end if _edit_document(_root(root), edit) else None


def unfreeze(
    root: Path | None, provider: str, model: str | None = None, *, account: str | None = None
) -> bool:
    """Lift the freezes set for exactly this account (every account when none is named): one
    model's, or all of them. A wider freeze stays. False when the file could not be written."""
    names = _spellings(provider, model) if model else None

    def lifted(key: tuple[str, str, str]) -> bool:
        return key[:2] == (provider, account or ANY) and (names is None or key[2] in names)

    def edit(document: dict[str, Any]) -> None:
        freezes = _live_freezes(document, datetime.now(UTC))
        _set_freezes(document, {key: end for key, end in freezes.items() if not lifted(key)})

    return _edit_document(_root(root), edit)


def _is_freeze(key: Key) -> bool:
    return key[2] is not None and key[2].startswith(_FREEZE)


def any_frozen(
    health: Mapping[Key, Health], provider: str, model: str | None, account: str | None
) -> bool:
    """Whether a freeze stops this model or, without one, any model of the account."""
    if model:
        return frozen(health, provider, model, account) is not None
    return any(
        _is_freeze(key) and key[0] == provider and key[1] in (ANY, account) for key in health
    )


def freeze_reasons(health: Mapping[Key, Health], provider: str | None = None) -> list[str]:
    """Every running user freeze in words, of one CLI when named."""
    return [
        reason(
            key[0],
            entry,
            None if (name := record_name(cast(str, key[2]))) == ANY else name,
            account=key[1],
        )
        for key, entry in health.items()
        if _is_freeze(key) and provider in (None, key[0])
    ]


def _update(
    root: Path,
    provider: str,
    account: str | None,
    code: Code | None,
    model: str | None,
    reset: datetime | None,
    *,
    all_models: bool = False,
    quota_only: bool = False,
) -> bool:
    return _locked(
        root,
        lambda path: _update_locked(
            path, provider, account, code, model, reset, all_models, quota_only
        ),
    )


def _update_locked(
    path: Path,
    provider: str,
    account: str | None,
    code: Code | None,
    model: str | None,
    reset: datetime | None,
    all_models: bool,
    quota_only: bool = False,
) -> bool:
    document = _read(path)
    if document is not None and (
        type(document.get("version")) is not int or document["version"] != 1
    ):
        return False
    if document is None:
        if path.exists():
            return False
        document = cast(dict[str, Any], {"version": 1, "providers": {}})
    providers = document.get("providers")
    if not isinstance(providers, dict):
        return False
    providers = cast(dict[str, Any], providers)
    raw = providers.get(provider)
    container = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
    # Keep old CLI-wide records as the default account's default when adding other records.
    if "code" in container:
        legacy = {key: container[key] for key in ("code", "until", "reset") if key in container}
        container = {
            "default": legacy,
            **({"accounts": container["accounts"]} if "accounts" in container else {}),
        }
    named = container.get("accounts")
    named = cast(dict[str, Any], named) if isinstance(named, dict) else {}
    # The default account's records are the provider object itself, a named account's the object
    # under accounts.<id>; each is edited alone and the other is kept as it was.
    if account is None:
        item = {key: value for key, value in container.items() if key != "accounts"}
    else:
        level = named.get(account)
        item = cast(dict[str, Any], level) if isinstance(level, dict) else {}
    if quota_only:
        if not _drop_quota(item, provider, model, all_models):
            return True
    elif code is None and all_models:
        if not item:
            return True
        item.clear()
    elif not _edit_level(item, provider, code, model, reset):
        return True
    if account is None:
        container = {**item, **({"accounts": named} if named else {})}
    else:
        if item:
            named[account] = item
        else:
            named.pop(account, None)
        container = {key: value for key, value in container.items() if key != "accounts"}
        if named:
            container["accounts"] = named
    if container:
        providers[provider] = container
    else:
        providers.pop(provider, None)
    write_file(path, json.dumps(document).encode())
    return True


def _drop_quota(item: dict[str, Any], provider: str, model: str | None, all_models: bool) -> bool:
    """Remove an account level's quota records: those of `model` and its group, all of them with
    `all_models`, and the account-wide one either way; False when none was there."""
    group = quota_group(provider, model) if model else None
    removed = False
    default = item.get("default")
    if isinstance(default, dict) and cast(dict[str, Any], default).get("code") == "quota":
        del item["default"]
        removed = True
    for name, only in (("models", model), ("groups", group)):
        table = item.get(name)
        if not isinstance(table, dict):
            continue
        table = cast(dict[str, Any], table)
        keys = list(table) if model is None and all_models else [only] if only else []
        for key in keys:
            entry = table.get(key)
            if isinstance(entry, dict) and cast(dict[str, Any], entry).get("code") == "quota":
                del table[key]
                removed = True
        if not table:
            item.pop(name)
    return removed


def _edit_level(
    item: dict[str, Any],
    provider: str,
    code: Code | None,
    model: str | None,
    reset: datetime | None,
) -> bool:
    """Add or remove one record of an account's level; False when nothing needs writing."""
    if code is None and not item:
        return False
    models = item.get("models")
    if not isinstance(models, dict):
        models = {}
    models = cast(dict[str, Any], models)
    groups = item.get("groups")
    if not isinstance(groups, dict):
        groups = {}
    groups = cast(dict[str, Any], groups)
    group = quota_group(provider, model) if model else None
    target = groups if code == "quota" and group else models
    key = group if code == "quota" and group else model
    previous = _entry(target.get(key) if key else item.get("default"), datetime.now(UTC))
    if code is None:
        if model:
            removed = models.pop(model, None) is not None
            removed_group = group is not None and groups.pop(group, None) is not None
            removed_default = item.pop("default", None) is not None
            if not removed and not removed_group and not removed_default:
                return False
        else:
            if "default" not in item:
                return False
            del item["default"]
    else:
        now = datetime.now(UTC)
        if code == "quota":
            if reset is None:
                if previous is not None:
                    return False  # an active record stands; a repeat does not extend it
                until = now + _QUOTA_GUESS
            elif reset.tzinfo is None or reset <= now:
                return False
            else:
                until = min(reset.astimezone(UTC), now + _MAX_TTL)
        else:
            until = now + timedelta(minutes=30) if code == "billing" else None
        entry = _merged_health(previous, code, until, reset)
        if entry == previous:
            return False
        if key:
            target[key] = dict(entry)
        else:
            item["default"] = dict(entry)
    if models:
        item["models"] = models
    else:
        item.pop("models", None)
    if groups:
        item["groups"] = groups
    else:
        item.pop("groups", None)
    return True


def _merged_health(
    previous: Health | None, code: Code, until: datetime | None, reset: datetime | None
) -> Health:
    if previous:
        old_code = previous["code"]
        if _PRIORITY[old_code] > _PRIORITY[code]:
            code = cast(Code, old_code)
        old_until = previous["until"]
        if old_until is None:
            until = None
        elif code == "quota" and reset is not None and "reset" not in previous:
            pass  # a reset time replaces the guess recorded before it, even when that is earlier
        elif until is not None:
            # A repeated quota reset beyond the cap must not extend it each time.
            if (
                code == "quota"
                and reset is not None
                and (previous_reset := previous.get("reset")) is not None
                and reset <= datetime.fromisoformat(previous_reset)
            ):
                return previous
            until = max(until, datetime.fromisoformat(old_until))
    if code == "auth":
        until = None
    entry: Health = {
        "code": code,
        "until": until.isoformat().replace("+00:00", "Z") if until else None,
    }
    if code == "quota" and reset is not None:
        entry["reset"] = reset.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return entry


def classify(
    status: InvocationStatus,
    error_code: str | None,
    error_message: str | None,
    reported_errors: Iterable[str],
) -> Code | None:
    if status is InvocationStatus.SUCCEEDED or error_code == BACKGROUND_TASKS_PENDING:
        return None
    reported = list(reported_errors)
    if (
        error_code is None
        and reported
        and all(code == BACKGROUND_TASKS_PENDING for code in reported)
    ):
        return None
    codes = {*(code for code in reported if code != BACKGROUND_TASKS_PENDING), error_code}
    known: set[Code] = {_CODES[code] for code in codes if code in _CODES}
    if known:
        return max(known, key=lambda code: _PRIORITY[code])
    if (
        codes.intersection(
            {
                "permission_denied",
                "output_limit_exceeded",
                "internal_error",
                "launch_error",
                "cancelled",
            }
        )
        or status is InvocationStatus.CANCELLED
    ):
        return None
    message = (error_message or "").lower()
    transient = bool(codes.intersection({"rate_limit", "429"})) or any(
        text in message for text in ("429", "rate limit", "too many requests")
    )
    hard_quota = any(
        text in message
        for text in ("quota", "usage limit", "weekly limit", "5-hour limit", "monthly limit")
    )
    for category, phrases in _TEXT.items():
        if category == "quota" and transient and not hard_quota:
            continue
        if any(text in message for text in phrases):
            return category
    return None


def blocker(
    result: InvocationResult, error_message: str | None, reported_errors: Iterable[str]
) -> Code | None:
    """The account blocker a failed result reports, if any."""
    if result.status is InvocationStatus.SUCCEEDED:
        return None
    return classify(
        result.status,
        result.error.code if result.error else None,
        error_message or (result.error.message if result.error else None),
        reported_errors,
    )


def observe_result(
    root: Path | None,
    result: InvocationResult,
    error_message: str | None,
    reported_errors: Iterable[str],
    model: str | None = None,
    reset: datetime | None = None,
    *,
    account: str | None = None,
) -> InvocationResult:
    if result.status is InvocationStatus.SUCCEEDED:
        if root is not None:
            clear(root, result.provider, model, all_models=False, account=account)
        return result
    category = blocker(result, error_message, reported_errors)
    if root is not None and category:
        record(root, result.provider, category, model, reset, account=account)
    error = result.error
    if (
        category == "quota"
        and result.status in (InvocationStatus.FAILED, InvocationStatus.BLOCKED)
        and error is not None
        and QUOTA_RESUME_HINT not in error.message
    ):
        hint = quota_hint(root, result.provider if root else None, account, model)
        return replace(result, error=replace(error, message=error.message + hint))
    return result
