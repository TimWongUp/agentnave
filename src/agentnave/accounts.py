"""Named CLI accounts (ADR-0108): the App-owned accounts.json and what an account launches with.

The default account is not in the file: it starts the CLI with the inherited environment and this
module never reads the file for it. A named account starts it with the registered configuration
directory in the Adapter's account environment variable, passed to the child only. Contact
details of an account (email, organization) live in the App and never reach this module.
"""

from __future__ import annotations

import hashlib
import os
import sys
import unicodedata
from collections.abc import Iterable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentnave.models import ACCOUNT_ID, RESERVED_ACCOUNT_ID

if TYPE_CHECKING:
    from agentnave.adapters.base import ProviderAdapter
    from agentnave.host import Host

# The CLIs that take named accounts; each also declares its account environment variable.
ACCOUNT_PROVIDERS = frozenset({"claude", "codex", "antigravity"})
_LABEL_MAX_LENGTH = 40
AGY_FILE_TOKEN_STORAGE = "AGY_CLI_FORCE_FILE_TOKEN_STORAGE"


class AccountsFileError(ValueError):
    """The App-owned accounts.json cannot be read or validated."""


def _absolute(value: str) -> bool:
    # Either platform's rule, so a file the App wrote on one system is read the same on any.
    return not value.startswith("~") and (
        PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()
    )


def normal_dir(value: str | Path) -> str:
    """A directory as accounts are compared by: normalized, case-folded where paths are."""
    return os.path.normcase(os.path.normpath(str(value)))


def _short_label(label: str) -> str:
    label = label.strip()
    if not 1 <= len(label) <= _LABEL_MAX_LENGTH or any(
        unicodedata.category(char) == "Cc" for char in label
    ):
        raise ValueError(
            f"label must be 1–{_LABEL_MAX_LENGTH} characters without control characters"
        )
    return label


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(pattern=ACCOUNT_ID)
    provider: Literal["claude", "codex", "antigravity"]
    label: str
    dir: str
    managed: bool
    kind: Literal["clean"] | None = None
    # A clean account spends the quota of this registered account of the same CLI; omitted, the
    # CLI's default account (ADR-0144).
    shares: str | None = None

    @model_validator(mode="after")
    def check_kind(self) -> Account:
        if self.kind is None and ("kind" in self.model_fields_set or self.provider != "claude"):
            raise ValueError("kind must be omitted for a Claude named account or set to 'clean'")
        if self.kind == "clean" and not self.managed:
            raise ValueError("clean accounts must be managed")
        if self.shares is not None and self.kind != "clean":
            raise ValueError("only a clean account has shares")
        return self

    @field_validator("id")
    @classmethod
    def unreserved_id(cls, value: str) -> str:
        _check_unreserved(value)
        return value

    @field_validator("label")
    @classmethod
    def short_label(cls, label: str) -> str:
        return _short_label(label)

    @field_validator("dir")
    @classmethod
    def absolute_dir(cls, value: str) -> str:
        if not _absolute(value):
            raise ValueError("dir must be an absolute path, not starting with ~")
        return value


class AccountsFile(BaseModel):
    """accounts.json: written by the App, read here; a hand-written copy on Linux."""

    model_config = ConfigDict(extra="forbid", strict=True)

    version: int = Field(ge=1, le=1)
    accounts: list[Account]
    # The name the user gave a CLI's default account, shown where the App lists accounts.
    default_labels: dict[Literal["claude", "codex", "antigravity"], str] = Field(
        default_factory=dict[Literal["claude", "codex", "antigravity"], str]
    )

    @field_validator("default_labels")
    @classmethod
    def short_default_labels(cls, labels: dict[str, str]) -> dict[str, str]:
        return {provider: _short_label(label) for provider, label in labels.items()}

    @model_validator(mode="after")
    def unique(self) -> AccountsFile:
        if len({account.id for account in self.accounts}) != len(self.accounts):
            raise ValueError("account ids must be unique")
        if len({normal_dir(account.dir) for account in self.accounts}) != len(self.accounts):
            raise ValueError("account directories must be unique")
        by_id = {account.id: account for account in self.accounts}
        for account in self.accounts:
            if account.shares is None:
                continue
            original = by_id.get(account.shares)
            if original is None or original.provider != account.provider:
                raise ValueError(
                    f"account {account.id!r} shares {account.shares!r}, which is not a "
                    f"registered {account.provider} account"
                )
            if original.kind == "clean":
                raise ValueError(
                    f"account {account.id!r} shares {account.shares!r}, which is a clean account"
                )
        return self


class AccountListing(BaseModel):
    """What a boss sees of a registered account: enough to name it in a dispatch."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    provider: str
    label: str
    kind: Literal["clean"] | None = Field(default=None, exclude_if=lambda v: v is None)
    available: Literal[False] | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: str | None = Field(default=None, exclude_if=lambda v: v is None)


def _check_unreserved(account: str) -> None:
    if account == RESERVED_ACCOUNT_ID:
        raise ValueError(f"account id {RESERVED_ACCOUNT_ID!r} is the default account's name")


def check_choice(provider: str, account: str | None) -> None:
    """The file-level rule for a seat choice: only a CLI that takes accounts may name one, and
    never by the default account's name."""
    if account is None:
        return
    if provider not in ACCOUNT_PROVIDERS:
        raise ValueError(f"{provider} does not take an account")
    _check_unreserved(account)


class _ProviderAccount(Protocol):
    @property
    def provider(self) -> str: ...
    @property
    def id(self) -> str: ...


def ids_by_provider(items: Iterable[_ProviderAccount]) -> dict[str, list[str]]:
    """Account ids grouped by their CLI, in listing order."""
    grouped: dict[str, list[str]] = {}
    for item in items:
        grouped.setdefault(item.provider, []).append(item.id)
    return grouped


def read_accounts() -> AccountsFile | None:
    """accounts.json; None when missing, which means no named account."""
    from agentnave.members import _read_app_file  # pyright: ignore[reportPrivateUsage]

    return _read_app_file("accounts.json", AccountsFile, AccountsFileError)


def listing() -> list[AccountListing]:
    """The registered accounts without directories or anything the App shows only locally."""
    document = read_accounts()
    return [
        AccountListing(id=found.id, provider=found.provider, label=found.label, kind=found.kind)
        for found in (document.accounts if document is not None else ())
    ]


def resolve(provider: str, account: str | None) -> Account | None:
    """The registered account a dispatch names; None for the default account, which reads nothing."""
    if account is None:
        return None
    check_choice(provider, account)
    document = read_accounts()
    for found in document.accounts if document is not None else ():
        if found.id == account and found.provider == provider:
            if found.provider == "antigravity" and sys.platform == "win32":
                raise ValueError("Antigravity clean accounts are unsupported on Windows")
            return found
    ids = (
        [found.id for found in document.accounts if found.provider == provider] if document else []
    )
    raise ValueError(
        f"Account {account!r} is not registered for {provider} in accounts.json; registered: "
        f"{', '.join(ids) or 'none'}. Add it in the AgentNave App or pick a registered account."
    )


def env_for(adapter: ProviderAdapter, account: str | None) -> dict[str, str]:
    """The environment a named account adds to the child; nothing for the default account.

    agy keeps its login in the system keychain unless told to use files, so a clean Antigravity
    account also forces file storage, over any value the inherited environment carries."""
    if account is None:
        return {}
    if adapter.account_env is None:
        raise ValueError(f"{adapter.name} does not take an account")
    found = resolve(adapter.name, account)
    assert found is not None
    env = {adapter.account_env: found.dir}
    if adapter.name == "antigravity":
        env[AGY_FILE_TOKEN_STORAGE] = "1"
    return env


def isolated_home_unset(env: dict[str, str]) -> tuple[str, ...]:
    """Legacy agy profile hints must not redirect readers away from the selected HOME."""
    return ("GEMINI_HOME",) if "HOME" in env else ()


def home_of(adapter: ProviderAdapter, account: str | None) -> str | None:
    """The resolved configuration directory an account's sessions live in, for comparing
    ownership; the default account's is what the inherited environment or the CLI default gives."""
    if adapter.account_env is None:
        return None
    if account is not None:
        found = resolve(adapter.name, account)
        assert found is not None
        return normal_dir(found.dir)
    # Windows resolves the default home via USERPROFILE; a clean agy HOME is POSIX-only.
    variable = (
        "USERPROFILE" if os.name == "nt" and adapter.account_env == "HOME" else adapter.account_env
    )
    inherited = os.environ.get(variable, "").strip()
    return normal_dir(
        os.path.abspath(inherited) if inherited else os.path.expanduser(adapter.account_home)
    )


def same_home(adapter: ProviderAdapter, first: str | None, second: str | None) -> bool:
    """Whether two accounts keep their native sessions in one directory; an account that is no
    longer registered counts only as itself."""
    if first == second:
        return True
    try:
        return home_of(adapter, first) == home_of(adapter, second)
    except ValueError:
        return False


def concurrency_bucket(
    provider: str, account: str | None, adapter: ProviderAdapter | None = None
) -> str:
    """The name one account's runs are counted under (ADR-0127), safe as a directory name.

    A clean account is counted with the account it shares quota with (ADR-0144). The default
    account is whatever the inherited configuration directory holds: a registered account's
    runs when it is that one's. Claude otherwise retains its directory-based bucket; the other
    CLIs retain their existing default bucket.
    """
    if account is not None:
        found = resolve(provider, account)
        assert found is not None
        if found.kind != "clean":
            return found.id
        if found.shares is not None:
            return found.shares
    from agentnave.adapters import get_adapter

    adapter = adapter or get_adapter(provider)
    inherited = home_of(adapter, None)
    if not inherited:
        return RESERVED_ACCOUNT_ID
    try:
        document = read_accounts()
    except AccountsFileError:
        document = None  # the default account never needs the file to start
    for known in document.accounts if document is not None else ():
        if known.provider == adapter.name and normal_dir(known.dir) == inherited:
            return known.id
    # Keep sharing the default lock with older servers for the newly supported CLIs.
    if adapter.name != "claude":
        return RESERVED_ACCOUNT_ID
    digest = hashlib.sha256(inherited.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    return f"{RESERVED_ACCOUNT_ID}-{digest}"


def quota_account(provider: str, account: str | None) -> str | None:
    """The account whose quota this one spends: itself, except a clean account, which spends
    that of the account it shares (None: the CLI's default account)."""
    if account is None:
        return None
    try:
        document = read_accounts()
    except ValueError:
        return account
    for found in document.accounts if document is not None else ():
        if found.id == account and found.provider == provider:
            return found.shares if found.kind == "clean" else account
    return account


def host_account(host: Host) -> str | None:
    """The account the host's own CLI runs as: the registered one whose directory is the
    service's inherited one, else None (the default account)."""
    from agentnave.adapters import get_adapter

    if host.provider is None:
        return None
    adapter = get_adapter(host.provider)
    try:
        inherited = home_of(adapter, None)
        document = read_accounts()
    except ValueError:
        return None
    for found in document.accounts if document is not None else ():
        if found.provider == adapter.name and normal_dir(found.dir) == inherited:
            return found.id
    return None


def is_host_account(host: Host, provider: str, account: str | None) -> bool:
    """Whether a seat's CLI and account are the host's own: the same CLI, and the default account
    (which inherits whatever the host runs as) or the host's registered one."""
    return (
        provider == host.provider
        and host.provider is not None
        and (account is None or account == host_account(host))
    )


def without_host_cli(
    excluded: frozenset[str], host: Host, provider: str, account: str | None
) -> frozenset[str]:
    """The exclusions that apply to a CLI run as this account. The host's own CLI is excluded
    only for its own account (ADR-0090, ADR-0108): another account of it is started by the
    service like any other CLI, so the host's exclusion of that CLI does not reach it."""
    if provider == host.provider and not is_host_account(host, provider, account):
        return excluded - {provider}
    return excluded


def connection_warnings(host: Host) -> list[str]:
    """Why the host's connection line may name another account than the one it runs as."""
    app_id = host.app_id or ""
    provider, _, named = app_id.partition("@")
    if not named or provider != host.provider:
        return []
    try:
        document = read_accounts()
    except ValueError:
        return []
    # Only a registered account id is told apart from the folder names of older split rows.
    if not any(found.id == named for found in (document.accounts if document else ())):
        return []
    actual = host_account(host)
    if actual == named:
        return []
    return [
        f"This connection is set up for account {named!r}, but the service runs as "
        f"{'account ' + repr(actual) if actual else 'the default account'} (decided by "
        "the inherited configuration directory); repair the connection in the AgentNave App"
    ]


def dispatch_warnings(host: Host, targets: Iterable[tuple[str, str | None]]) -> list[str]:
    """What a dispatch receipt tells about the accounts it starts: a login override in the
    environment (named accounts only; the default account is unchanged) and a connection line
    naming another account than the one the service runs as."""
    from agentnave.adapters import get_adapter

    found: list[str] = []
    providers = dict.fromkeys(targets)
    for provider, account in providers:
        if account is not None:
            found.extend(
                warning
                for warning in get_adapter(provider).account_warnings(os.environ)
                if warning not in found
            )
    if any(provider == host.provider for provider, _ in providers):
        found.extend(connection_warnings(host))
    return found


CLEAN_MARK = "干净"


def default_label_of(provider: str) -> str | None:
    """The user's display name for a CLI's default account, or None when unset or unreadable."""
    if provider not in ACCOUNT_PROVIDERS:
        return None
    try:
        document = read_accounts()
    except ValueError:
        return None
    if document is None:
        return None
    for key, label in document.default_labels.items():
        if key == provider:
            return label
    return None


def label_of(account: str | None) -> str | None:
    """The display name of a registered account, or its id when it is gone or the file is broken.
    A clean account's carries a mark, so it never passes for the account it shares quota with."""
    if account is None:
        return None
    try:
        document = read_accounts()
    except ValueError:
        return account
    for found in document.accounts if document is not None else ():
        if found.id == account:
            return f"{found.label} · {CLEAN_MARK}" if found.kind == "clean" else found.label
    return account
