"""The MCP projection of list_members rows: one summary row per CLI unless a CLI is expanded.

Seat selection reads the full rows from members.list_members; only the tool output is shortened.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, get_args

from pydantic import Field

from agentnave.members import ListedMember, MemberDetails, Mode, ProviderName
from agentnave.orchestration_roles import StrictModel

DEFAULT_ACCOUNT = "default"
_MODES: tuple[Mode, ...] = get_args(Mode.__value__)


class ModeDefault(StrictModel):
    model: str
    effort: str | None = Field(default=None, exclude_if=lambda v: v is None)


class MemberSummary(StrictModel):
    provider: ProviderName
    model_count: int
    any_model: bool = Field(default=False, exclude_if=lambda v: not v)
    defaults: dict[Mode, ModeDefault] = Field(
        default_factory=dict[Mode, ModeDefault], exclude_if=lambda v: not v
    )
    # None means all modes; [] means configured but not permitted in any mode.
    modes: list[Mode] | None = None
    accounts: list[str] = Field(min_length=1)
    error: str | None = Field(default=None, exclude_if=lambda v: v is None)


class ExpandedMember(MemberDetails):
    accounts: list[str] = Field(min_length=1)
    modes: list[Mode] | None = None
    default: Literal[True] | list[Mode] | None = None


type MemberRow = MemberSummary | ExpandedMember


def _account(member: ListedMember) -> str:
    return member.account if member.account is not None else DEFAULT_ACCOUNT


def _mode_set(rows: Sequence[ListedMember], all_modes: Sequence[Mode]) -> list[Mode] | None:
    used = {mode for row in rows for mode in (all_modes if row.modes is None else row.modes)}
    return None if used >= set(all_modes) else [mode for mode in all_modes if mode in used]


def _summary(
    provider: ProviderName, rows: Sequence[ListedMember], all_modes: Sequence[Mode]
) -> list[MemberSummary]:
    by_account: dict[str, list[ListedMember]] = {}
    for row in rows:
        by_account.setdefault(_account(row), []).append(row)
    groups: dict[tuple[Mode, ...] | None, list[str]] = {}
    for account, account_rows in by_account.items():
        found = _mode_set(account_rows, all_modes)
        groups.setdefault(None if found is None else tuple(found), []).append(account)
    result: list[MemberSummary] = []
    for key, names in groups.items():
        # Rows of accounts with one mode set differ only by account, so the first one's describe all.
        sample = by_account[names[0]]
        defaults: dict[Mode, ModeDefault] = {}
        for row in sample:
            for mode in all_modes if row.default is True else row.default or ():
                # A default counts only where the row may run, as the host's account may not.
                if row.modes is None or mode in row.modes:
                    defaults.setdefault(mode, ModeDefault(model=row.model, effort=row.effort))
        errors = sorted({row.error for row in sample if row.error is not None})
        result.append(
            MemberSummary(
                provider=provider,
                model_count=len({row.model for row in sample if row.model != "*"}),
                any_model=any(row.model == "*" for row in sample),
                defaults=defaults,
                modes=None if key is None else list(key),
                accounts=names,
                error="; ".join(errors) or None,
            )
        )
    return result


def _expanded(rows: Sequence[ListedMember]) -> list[ExpandedMember]:
    merged: dict[str, ExpandedMember] = {}
    for row in rows:
        fields = row.model_dump(exclude={"account"})
        key = repr(sorted(fields.items()))
        if (found := merged.get(key)) is not None:
            found.accounts.append(_account(row))
        else:
            merged[key] = ExpandedMember(**fields, accounts=[_account(row)])
    return list(merged.values())


def project_members(
    members: Sequence[ListedMember],
    expand: ProviderName | None = None,
    all_modes: Sequence[Mode] = _MODES,
) -> list[MemberRow]:
    """Summarize each CLI in first-row order; the expanded CLI keeps its model rows, merged
    where they differ only by account."""
    by_provider: dict[ProviderName, list[ListedMember]] = {}
    for member in members:
        by_provider.setdefault(member.provider, []).append(member)
    result: list[MemberRow] = []
    for provider, rows in by_provider.items():
        if provider == expand:
            result.extend(_expanded(rows))
        else:
            result.extend(_summary(provider, rows, all_modes))
    return result
