from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast, get_args

import pytest
from conftest import write_group_seats
from pydantic import ValidationError

from agentnave.accounts import AccountsFile
from agentnave.adapters import get_adapter
from agentnave.adapters.base import AdapterHooks
from agentnave.bots import BotRoomsFile, BotsFile
from agentnave.host import Host
from agentnave.host_choice import default_host_cli_mode
from agentnave.library import LibraryFile, LibraryKeysFile, LibraryProposal
from agentnave.member_policy import cli_confirmed
from agentnave.members import (
    MemberFile,
    MemberFileError,
    OrchestrationFile,
    PermissionFile,
    PermissionFileError,
    ProviderExcludedError,
    ProviderName,
    ReviewFile,
    ReviewSeat,
    SettingsFileError,
    _read_app_file,  # pyright: ignore[reportPrivateUsage]
    apply_member,
    list_members,
    read_account_concurrencies,
    read_max_running,
    read_members,
    read_permissions,
    role_seat,
    validate_task_seat,
)
from agentnave.models import ProviderOption
from agentnave.orchestration_roles import (
    DecisionModelFile,
    OrchestrationGroup,
    OrchestrationRole,
    OrchestrationStatus,
    SeatsFile,
    role_catalog,
)
from agentnave.review_settings import ReviewSettingsFile
from agentnave.review_slots import ReviewSlotsFile
from agentnave.seats import DecisionModelFileError, SeatsFileError, read_decision_model, task_seats
from agentnave.t3_seats import T3SeatsFile
from agentnave.task_start import role_access

APP_FILES = Path(__file__).parent / "fixtures" / "app-files"
APP_MODELS: dict[
    str,
    type[
        MemberFile
        | ReviewFile
        | ReviewSettingsFile
        | ReviewSlotsFile
        | OrchestrationFile
        | PermissionFile
        | SeatsFile
        | DecisionModelFile
        | AccountsFile
        | BotsFile
        | BotRoomsFile
        | T3SeatsFile
        | LibraryFile
        | LibraryKeysFile
        | LibraryProposal
    ],
] = {
    "accounts": AccountsFile,
    "bots": BotsFile,
    "bot-rooms": BotRoomsFile,
    "members": MemberFile,
    "seats": SeatsFile,
    "decision-model": DecisionModelFile,
    "review": ReviewFile,
    "review-settings": ReviewSettingsFile,
    "review-slots": ReviewSlotsFile,
    "orchestration": OrchestrationFile,
    "permissions": PermissionFile,
    "t3-seats": T3SeatsFile,
    "library": LibraryFile,
}


def _installed_cli(_adapter: AdapterHooks) -> bool:
    # Configuration tests do not depend on the machine's installed CLIs.
    return True


def test_role_catalog_covers_wire_seats_and_top_level_bindings() -> None:
    catalog = role_catalog()
    assert len(catalog) == 2
    assert {role.group for role in catalog} == set(get_args(OrchestrationGroup.__value__))
    assert {
        f"{role.seat_prefix}-{difficulty}"
        for role in catalog
        for difficulty in ("easy", "medium", "hard")
    } | {"image-generator"} == set(get_args(OrchestrationRole.__value__))
    for role in catalog:
        assert role.group in OrchestrationStatus.model_fields
        for difficulty in ("easy", "medium", "hard"):
            assert role_access(f"{role.seat_prefix}-{difficulty}") == role.access

    from agentnave import orchestration_roles

    rules = json.loads(
        Path(orchestration_roles.__file__).with_name("orchestration_rules.json").read_text("utf-8")
    )
    assert "en" not in rules
    assert set(rules["order"]) == {"meetings", "split", "decision"}
    known_steps = (
        set(rules["sections"])
        | set(rules["switches"]) - {"lead_only", "boss_core"}
        | {"meeting_defaults", "enabled_roles"}
    )
    for steps in rules["order"].values():
        assert steps and set(steps) <= known_steps
    for line_switch in ("lead_only", "boss_core"):
        lead = rules["switches"][line_switch]
        assert set(lead["replaces_in"]) == {"shared"}
        for name in lead["replaces_in"]:
            assert lead["when_false"] in rules["sections"][name]
    # New split_options keys (parallel_writes) and legacy parallel preset both stay readable.
    assert OrchestrationFile.model_validate(
        {"version": 1, "preset": "split", "split_options": {"parallel_writes": True}}
    ).enabled(Host("codex", "env"))
    assert OrchestrationFile.model_validate({"version": 1, "preset": "parallel"}).enabled(
        Host("codex", "env")
    )
    # The decision text has no per-group seat lines.
    assert "enabled_roles" not in rules["order"]["decision"]
    assert set(rules["t3_order"]) == {"split", "decision", "custom"}
    for mode, steps in rules["t3_order"].items():
        assert steps and set(steps) <= set(rules["sections"]), mode
        combined = "".join(rules["sections"][step] for step in steps)
        assert combined.startswith(
            "\n\n### Inside T3 Code: do not use the dispatch steps or seats above\n\n"
        )
        assert "`recommend_seat`" in combined and "`delegate_task`" in combined
        assert "When the user names a CLI, T3 account or model" in combined
        assert "Meetings still use AgentNave" in combined
    only = rules["t3_only"]
    assert only["base"] and set(only["base"]) <= known_steps
    assert only["dispatch"] and set(only["dispatch"]) <= set(rules["sections"])
    assert "t3_other" not in rules
    assert rules["sections"]["t3_non_t3_heading"] == "\n\n### Dispatching outside T3 Code\n"
    assert "the decision model picks the seat" in rules["sections"]["t3_pick_decision"]
    assert (
        "first get the T3 seats and specialist descriptions without a task"
        in rules["sections"]["t3_pick_boss"]
    )
    entry = rules["sections"]["t3_entry"]
    assert "`recommend_seat`" in entry and "`delegate_task`" in entry
    assert (
        "`start_bot`" in entry
        and "only picks and starts nothing" in entry
        and "remote tasks carry no local specialists or memory" in entry
    )
    assert "orchestrator_capabilities" not in entry
    for steps in [*rules["t3_order"].values(), only["dispatch"]]:
        assert steps[1] == "t3_entry"
    assert (
        "`auto`, pass `access`; a match is dispatched directly"
        in rules["sections"]["dispatch_decision"]
    )
    assert "Do not fall back after a failure or block" in rules["sections"]["dispatch_decision"]
    assert "`start_bot`" in rules["sections"]["dispatch_decision"]
    assert "`start_bot`" in rules["sections"]["dispatch_split"]
    assert "no fallback when blocked" in rules["sections"]["dispatch_split"]
    assert "seat='auto' needs access" not in rules["sections"]["dispatch_decision"]
    assert "Codex" in rules["sections"]["codex_entry_insert"]
    assert (
        "do not skip seat picking or do the work yourself instead" in rules["sections"]["t3_tail"]
    )
    assert "for any other reason, do not switch" in rules["sections"]["t3_tail"]
    assert "add no permissions for a named specialist" in rules["sections"]["t3_tail"]
    assert "t3_worktree_handoff" in rules["sections"]["t3_tail"]
    assert (
        "On this machine, if it hits a usage limit, get a fallback through `recommend_seat`; stop if there is none or substitution is forbidden"
        in rules["sections"]["t3_tail"]
    )
    assert "agn-manager" in rules["sections"]["shared"]
    assert (
        "specialists" in rules["sections"]["shared"]
        and "never dispatch or hold meetings" in rules["sections"]["shared"]
    )
    assert all(not step.startswith("t3_") for steps in rules["order"].values() for step in steps)
    assert set(rules["meeting_defaults"]["provider_names"]) == set(get_args(ProviderName.__value__))

    providers_rs = (
        Path(__file__).resolve().parents[1] / "apps" / "tray" / "src" / "providers.rs"
    ).read_text("utf-8")
    match = re.search(
        r"pub const LAUNCH_HOST_CLIS:\s*\[&str;\s*\d+\]\s*=\s*\[([^\]]*)\];", providers_rs
    )
    assert match is not None
    tray_launch_hosts = set(re.findall(r'"([^"]+)"', match.group(1)))
    adapter_launch_hosts = {
        name
        for name in get_args(ProviderName.__value__)
        if get_adapter(name).default_host_cli_mode == "launch"
    }
    assert tray_launch_hosts == adapter_launch_hosts == {"antigravity"}
    assert default_host_cli_mode(Host("antigravity", "parent")) == "launch"
    assert default_host_cli_mode(Host("antigravity", "parent", app_id="antigravity")) == "launch"
    assert default_host_cli_mode(Host("claude", "env")) == "subagent"
    assert default_host_cli_mode(Host("workbuddy", "env")) == "subagent"
    assert default_host_cli_mode(Host()) == "subagent"
    assert OrchestrationFile(version=1).host_cli_mode(Host("antigravity", "parent")) == "launch"
    assert (
        OrchestrationFile(version=1, host_cli={"antigravity": "subagent"}).host_cli_mode(
            Host("antigravity", "parent")
        )
        == "subagent"
    )


def test_host_cli_mode_falls_back_when_orchestration_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.host_choice import host_cli_mode

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    path = tmp_path / "orchestration.json"
    host = Host("antigravity", "parent", app_id="antigravity")
    path.write_text('{"version": 1, "host_cli": {"antigravity": "skip"}')
    assert host_cli_mode(host) == "subagent"
    path.unlink()
    path.mkdir()
    assert host_cli_mode(host) == "subagent"


def test_host_cli_mode_old_connection_cannot_identify_saved_row() -> None:
    host = Host("antigravity", "parent")
    for choice in ("skip", "subagent"):
        roles = OrchestrationFile.model_validate(
            {
                "version": 1,
                "effective_apps": {"antigravity": "split"},
                "host_cli": {"antigravity": choice},
            }
        )
        assert roles.host_cli_mode(host) == "subagent"
    assert OrchestrationFile(version=1, effective_apps={}).host_cli_mode(host) == "subagent"
    assert (
        OrchestrationFile(version=1, effective_apps={}).host_cli_mode(
            Host("antigravity", "parent", app_id="antigravity")
        )
        == "launch"
    )


@pytest.mark.parametrize("switches", [{}, {"enabled_roles": None}, {"enabled_roles": []}])
def test_role_switch_defaults_hide_fields_and_preserve_bindings(
    switches: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    binding = {"provider": "claude", "model": "saved"}
    raw = {
        "version": 1,
        "preset": "split",
        **{role.group: {"easy": binding} for role in role_catalog()},
        **switches,
    }
    path = tmp_path / "orchestration.json"
    write_group_seats(path, raw)
    expected: set[str] = {"explorer", "worker"} if switches.get("enabled_roles") is None else set()
    host = Host("codex", "env")
    status = list_members(frozenset(), host).orchestration.model_dump()
    assert {role.group for role in role_catalog() if role.group in status} == expected
    assert set(status["scopes"]) == expected
    saved = SeatsFile.model_validate_json((tmp_path / "seats.json").read_bytes())
    assert len(saved.seats) == len(role_catalog())
    for role in role_catalog():
        assert (role_seat(f"{role.seat_prefix}-easy", host) is not None) is (role.group in expected)
    assert json.loads(path.read_text()) == {"version": 1, "preset": "split"}


def test_disabled_orchestration_hides_seats_and_does_not_apply_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    seat = {"provider": "claude", "model": "sonnet"}
    path = tmp_path / "orchestration.json"
    document: dict[str, Any] = {
        "version": 1,
        "preset": "off",
        "explorer": {"easy": seat},
        "worker": {"hard": seat},
        "custom_seats": [_custom_seat("s-ui", "claude", "write", difficulty="hard")],
        "image_generation": seat,
    }

    def check(host: Host, enabled: bool) -> None:
        write_group_seats(path, document)
        status = list_members(frozenset(), host).orchestration
        assert status.enabled is enabled
        assert bool(status.explorer) is enabled
        assert bool(status.worker) is enabled
        assert bool(status.image_generation) is (enabled and host.provider != "claude")
        assert (role_seat("explorer-easy", host) is not None) is enabled
        assert (role_seat("worker-hard", host) is not None) is enabled
        assert (role_seat("s-ui", host) is not None) is enabled
        assert (role_seat("image-generator", host) is not None) is (
            enabled and host.provider != "claude"
        )

    assert not SeatsFile.model_validate(
        {"version": 1, "seats": [_image_seat("image-generator", "codebuddy", "生图")]}
    ).visible(Host("workbuddy"))
    codex, claude = Host("codex", "env"), Host("claude", "env")
    check(codex, False)
    document["apps"] = {"codex": "split"}
    check(codex, True)
    check(claude, False)
    document["preset"] = "parallel"
    document["apps"] = {"codex": "off"}
    check(codex, False)
    check(claude, True)
    # The App's resolved groups win over individual raw choices, and accounts stay separate.
    document["effective_apps"] = {"codex": "off", "codex@work": "split", "grok": "parallel"}
    check(codex, False)
    check(Host("codex", "env", "codex@work"), True)
    check(Host("grok", "env", "grok"), True)
    check(claude, False)  # no connected row in the resolved map
    document["effective_apps"] = {"codex": "meetings", "codex@work": "split"}
    document["meeting"] = {
        "count": 3,
        "seats": [{"provider": "codex", "model": "gpt-6.1-sol", "effort": "high"}, None],
    }
    check(Host("codex", "env", "codex"), False)
    check(Host("codex", "env", "codex@work"), True)
    assert list_members(frozenset(), Host("codex", "env", "codex")).orchestration_error is None
    document["effective_apps"] = {"codex": "split", "codex@work": "off"}
    check(codex, False)  # an old connection cannot borrow a different account's mode
    check(Host("codex", "env", "codex"), True)
    check(Host("codex", "env", "codex@work"), False)
    document["effective_apps"] = {"codex": "split"}
    check(codex, False)  # another account may be missing because its repair failed
    check(Host("codex", "env", "codex"), True)
    document["effective_apps"] = {}
    check(codex, False)
    # Turning orchestration off preserves the saved picks for the next enable.
    assert len(json.loads((tmp_path / "seats.json").read_text())["seats"]) == 4


def test_interface_seat_never_borrows_the_worker_seat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    general = {"provider": "codex", "model": "general"}
    interface = {"provider": "antigravity", "model": "interface"}
    document = {
        "version": 1,
        "preset": "split",
        "worker": {"hard": general},
        "custom_seats": [
            _custom_seat(
                "s-ui", "antigravity", "write", difficulty="easy", model=interface["model"]
            )
        ],
    }
    write_group_seats(tmp_path / "orchestration.json", document)
    host = Host("claude", "env")
    status = list_members(frozenset(), host).orchestration
    assert set(status.worker) == {"hard"}
    assert set(status.custom_seats) == {"s-ui"}
    assert status.custom_seats["s-ui"].model == "interface"
    assert role_seat("worker-frontend-hard", host) is None
    assert cast(ReviewSeat, role_seat("s-ui", host)).model == "interface"
    assert role_seat("worker-easy", host) is None
    assert status.image_generation == {}
    assert role_seat("image-generator", host) is None
    # `image-generator` is a seat only while the table holds it.
    with pytest.raises(MemberFileError, match="does not exist in seats.json"):
        role_seat("image-generator", host, required=True)
    # Old seat fields cannot invalidate the host preset.
    assert OrchestrationFile.model_validate(
        {**document, "image_generation": {"hard": general}}
    ).enabled(host)


@pytest.mark.parametrize(
    "sample",
    # Retired file contract belongs to the old tray. The service ignores old seat fields.
    sorted(p for p in APP_FILES.glob("*/*.json") if p.parent.name != "decision-seats"),
    ids=lambda path: f"{path.parent.name}/{path.stem}",
)
def test_app_file_samples_agree_with_the_tray(
    sample: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The tray checks the same samples (apps/tray/src/members/tests.rs), so a file the App
    saves is one the server reads, and one the App refuses the server refuses too."""
    from agentnave.members import (
        DEFAULT_MAX_RUNNING,
        read_history_retention_days,
        read_memory_settings,
    )

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))

    def check() -> object:
        if sample.parent.name == "settings":
            (tmp_path / "settings.json").write_bytes(sample.read_bytes())
            caplog.clear()
            if sample.stem.startswith("invalid-memory-"):
                # A broken section fails only its own reader, never the rest of the file.
                assert read_max_running() == DEFAULT_MAX_RUNNING
                assert read_account_concurrencies()
                assert read_history_retention_days(tmp_path) is None
                assert "History cleanup is disabled" not in caplog.text
                return read_memory_settings()
            days = read_history_retention_days(tmp_path)
            if "History cleanup is disabled" in caplog.text:
                raise SettingsFileError("invalid history_retention_days")
            return (
                read_max_running(),
                read_account_concurrencies(),
                read_memory_settings(),
                days,
            )
        if sample.parent.name == "library":
            model = (
                LibraryKeysFile
                if "keys" in sample.name
                else LibraryProposal
                if "proposal" in sample.name
                else LibraryFile
            )
            return model.model_validate_json(sample.read_bytes())
        return APP_MODELS[sample.parent.name].model_validate_json(sample.read_bytes())

    if sample.parent.name == "orchestration" and sample.stem in {
        "invalid-blank-model",
        "invalid-difficulty",
        "invalid-duplicate-role",
        "invalid-frontend-difficulty",
        "invalid-image-seat",
        "invalid-unknown-role",
    }:
        assert isinstance(check(), OrchestrationFile)
    elif sample.stem.startswith("valid-"):
        check()
    else:
        with pytest.raises((ValidationError, SettingsFileError)):
            check()


@pytest.mark.parametrize(
    "bad_scorer",
    [
        {"default_source": "ollama"},
        {"allowed_dirs": ["relative/path"]},
        {"allowed_dirs": [f"/tmp/d{i}" for i in range(21)]},
        [],
    ],
)
def test_legacy_scorer_section_is_ignored(
    bad_scorer: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from agentnave.members import (
        read_account_concurrencies,
        read_history_retention_days,
        read_memory_settings,
    )

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text(
        json.dumps(
            {
                "version": 1,
                "max_running": 4,
                "account_concurrency": {"claude": 2},
                "history_retention_days": 30,
                "scorer": bad_scorer,
            }
        ),
        encoding="utf-8",
    )

    caplog.clear()
    assert read_max_running() == 4
    assert read_account_concurrencies()["claude"] == 2
    assert read_history_retention_days(tmp_path) == 30
    assert "History cleanup is disabled" not in caplog.text
    assert read_memory_settings().root is None


def test_office_limit_never_affects_service_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.members import (
        read_account_concurrencies,
        read_history_retention_days,
        read_memory_settings,
    )

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    sample = APP_FILES / "settings" / "valid-office-desk-limit.json"
    settings = json.loads(sample.read_bytes())
    for limit in (settings["office_desk_limit"], 0, "invalid"):
        settings["office_desk_limit"] = limit
        (tmp_path / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        assert read_max_running() == 4
        assert read_account_concurrencies()["claude"] == 2
        assert read_history_retention_days(tmp_path) == 30
        assert read_memory_settings().root is None


def test_named_accounts_are_chosen_cooled_and_hosted_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health
    from agentnave.seat_fallbacks import select

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    work, personal = tmp_path / "work-home", tmp_path / "personal-home"
    (tmp_path / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "工作",
                        "dir": str(work),
                        "managed": True,
                    },
                    {
                        "id": "a2",
                        "provider": "claude",
                        "label": "个人",
                        "dir": str(personal),
                        "managed": False,
                    },
                ],
            }
        )
    )
    seat = {
        "provider": "claude",
        "model": "opus",
        "account": "ghost",  # a valid file may name an account that is not registered
        "fallbacks": [
            {"provider": "claude", "model": "opus", "account": "work"},
            {"provider": "claude", "model": "opus", "account": "a2"},
            {"provider": "claude", "model": "opus"},
        ],
    }
    (tmp_path / "review.json").write_text(
        json.dumps({"version": 1, "seats": {"security-reviewer": seat}})
    )
    host = Host("codex", "env")
    listed = list_members(frozenset(), host)
    # Only an id and a display name are listed; never the directory.
    assert [(a.id, a.label) for a in listed.accounts] == [("work", "工作"), ("a2", "个人")]
    assert "dir" not in listed.model_dump_json() and str(work) not in listed.model_dump_json()
    status = listed.review["review-verify"]
    assert status.derived_from == "security-reviewer" and status.source == "review.json"
    assert status.fallback_position == 1 and status.account == "work"
    assert [(c.account, c.available) for c in status.fallbacks] == [
        ("work", True),
        ("a2", True),
        (None, True),
    ]
    configured = role_seat("security-reviewer", host)
    assert configured is not None
    chosen, receipt = select(configured, host, frozenset())
    assert (chosen.account, chosen.alone().fallbacks) == ("work", [])
    assert receipt is not None and receipt["skipped"][0]["reason"].startswith("Account 'ghost'")

    # Cooling one account takes only that account's choice out.
    provider_health.record(tmp_path, "claude", "auth", "opus", account="work")
    chosen, receipt = select(configured, host, frozenset())
    assert chosen.account == "a2" and receipt is not None and receipt["position"] == 2
    # The same model under another account is a candidate of its own in a random draw.
    random_pick, _ = select(
        configured, host, frozenset(), randomize=True, randrange=lambda total: total - 1
    )
    assert random_pick.account is None

    # A seat is the host's own only for the host's own account (decided by the inherited
    # configuration directory); the default account inherits what the host runs as.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
    claude = Host("claude", "env")
    provider_health.clear(tmp_path, "claude", account="work")
    mine = list_members(frozenset(), claude).review["review-verify"]
    assert mine.account == "work" and mine.native is True
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(personal))
    other = list_members(frozenset(), claude).review["review-verify"]
    assert other.account == "work" and other.native is None
    # The host's exclusion of its own CLI does not reach another account of it.
    excluded = list_members(frozenset({"claude"}), claude).review["review-verify"]
    assert excluded.account == "work" and excluded.reason is None
    # An image seat of another account of the same CLI is not the host drawing for itself.
    (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "decision"}))
    _write_seats(
        tmp_path,
        [
            {**_image_seat("image-generator", "claude", "写实"), "account": "work"},
        ],
    )
    assert list(task_seats(claude) or {}) == ["image-generator"]
    # Naming the CLI with that seat starts it as the seat's account, not the host's own.
    from agentnave.task_start import StartArguments

    arguments = StartArguments("claude", str(tmp_path), None, "image-generator", None)
    arguments.resolve_seat(claude)
    assert arguments.account == "work" and "account (image-generator seat)" in arguments.defaults


def test_member_structure_references_and_effective_overrides() -> None:
    shared = {"efforts": ["medium", "high"], "effort": "high", "options": {"agent": "shared"}}
    document: dict[str, object] = {
        "version": 1,
        "clis": {"claude": {"models": {"chosen": shared}}},
        "modes": {
            "task": {
                "claude": {
                    "models": ["chosen"],
                    "default": "chosen",
                    "overrides": {"chosen": {"effort": "medium", "options": {}}},
                }
            }
        },
    }
    parsed = MemberFile.model_validate(document)
    options, defaults = parsed.apply("task", "claude", {}, frozenset())
    assert options == {"model": "chosen", "effort": "medium"}
    assert defaults == ["model", "effort"]
    # A missing mode is unrestricted, and shared defaults still apply to a known model.
    assert parsed.apply("discussion", "claude", {"model": "chosen"}, frozenset({"claude"})) == (
        {"model": "chosen", "effort": "high", "agent": "shared"},
        ["effort", "agent"],
    )
    assert parsed.apply("discussion", "grok", {}, frozenset({"grok"})) == ({}, [])
    # Turning an allow-list off keeps each CLI's default model for that unrestricted mode.
    kept = MemberFile.model_validate(dict(document, defaults={"discussion": {"claude": "chosen"}}))
    assert kept.apply("discussion", "claude", {}, frozenset()) == (
        {"model": "chosen", "effort": "high", "agent": "shared"},
        ["model", "effort", "agent"],
    )
    with pytest.raises(ProviderExcludedError, match="excluded by this host"):
        parsed.apply("task", "claude", {}, frozenset({"claude"}))
    # Fresh copies cover structural rules without depending on Adapter semantics.
    invalid: list[dict[str, object]] = [
        dict(document, unknown=True),
        dict(document, version=True),
        dict(document, clis={"unknown": {"models": {}}}),
        dict(document, modes={"unknown": {}}),
        dict(document, modes={"task": {"claude": {"models": ["missing"]}}}),
        dict(document, modes={"task": {"claude": {"models": [], "default": "missing"}}}),
        dict(document, modes={"task": {"claude": {"models": [], "extra": True}}}),
        dict(document, defaults={"task": {"claude": "chosen"}}),
        dict(document, defaults={"discussion": {"claude": "missing"}}),
        dict(document, modes={"task": {"claude": {"models": [], "overrides": {"missing": {}}}}}),
        dict(document, clis={"claude": {"models": {"chosen": {"options": {"model": "x"}}}}}),
        dict(document, clis={"claude": {"models": {"chosen": {"options": {"effort": "high"}}}}}),
        dict(document, clis={"claude": {"models": {"chosen": {"options": {"agent": []}}}}}),
        dict(
            document,
            clis={"claude": {"models": {"chosen": {"efforts": ["high"], "effort": "low"}}}},
        ),
        dict(
            document,
            modes={
                "task": {"claude": {"models": [], "overrides": {"chosen": {"efforts": ["low"]}}}}
            },
        ),
    ]
    invalid.extend(
        {key: value for key, value in document.items() if key != missing}
        for missing in ("version", "clis", "modes")
    )
    for value in invalid:
        with pytest.raises(ValidationError):
            MemberFile.model_validate_json(json.dumps(value))


def test_missing_members_apply_only_the_default_tier_and_ignore_legacy_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(root))
    assert read_members() is None and not root.exists()
    # Without any App file the default "full" permission tier applies.
    assert apply_member(None, "task", "claude", {"model": "explicit"}, frozenset()) == (
        {
            "model": "explicit",
            "permission_mode": "bypassPermissions",
            "permission_fallback": "auto",
        },
        ["permission_mode", "permission_fallback"],
    )
    with pytest.raises(ValueError, match="excluded"):
        apply_member(None, "task", "claude", {}, frozenset({"claude"}))
    root.mkdir()
    (root / "profiles.json").write_text("broken legacy data", encoding="utf-8")
    assert read_members() is None
    assert list(root.iterdir()) == [root / "profiles.json"]


def test_model_allowlist_requires_a_model_and_discussion_defaults_keep_pi_backend() -> None:
    document = MemberFile.model_validate(
        {
            "version": 1,
            "clis": {
                "pi": {
                    "models": {
                        "chosen": {
                            "effort": "high",
                            "options": {"provider": "backend", "tools": "read"},
                        }
                    }
                }
            },
            "modes": {
                "task": {"pi": {"models": ["chosen"]}},
                "discussion": {"pi": {"models": ["chosen"]}},
            },
        }
    )
    for mode in ("task", "discussion"):
        with pytest.raises(ValueError, match="Model is required.*allowed models: chosen"):
            apply_member(document, mode, "pi", {}, frozenset())
    assert apply_member(document, "discussion", "pi", {"model": "chosen"}, frozenset()) == (
        {"model": "chosen", "effort": "high", "provider": "backend", "tools": "read"},
        ["effort", "provider", "tools"],
    )
    assert apply_member(
        document, "discussion", "pi", {"model": "chosen", "provider": "explicit"}, frozenset()
    ) == (
        {"model": "chosen", "provider": "explicit", "effort": "high", "tools": "read"},
        ["effort", "tools"],
    )


def test_member_file_errors_are_typed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    path = tmp_path / "members.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(MemberFileError, match="Invalid members.json"):
        read_members()
    path.unlink()
    path.mkdir()
    with pytest.raises(MemberFileError, match="Unable to read members.json"):
        read_members()


def test_without_a_model_the_cli_default_model_keeps_its_saved_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    document = MemberFile.model_validate(
        {
            "version": 1,
            "clis": {"grok": {"models": {"grok-4.7": {"effort": "low", "options": {"x": 1}}}}},
            "modes": {},
        }
    )
    assert document.apply("task", "grok", {}, frozenset()) == ({}, [])
    (tmp_path / "cli-defaults.json").write_text(
        json.dumps({"version": 1, "clis": {"grok": {"model": "grok-4.7", "effort": "high"}}}),
        encoding="utf-8",
    )
    # The model stays the CLI's choice; only the settings saved for it are applied.
    assert document.apply("task", "grok", {}, frozenset()) == (
        {"effort": "low", "x": 1},
        ["effort", "x"],
    )
    assert document.apply("task", "grok", {"model": "grok-4.6"}, frozenset()) == (
        {"model": "grok-4.6"},
        [],
    )


def test_a_call_without_a_level_passes_the_cli_default_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "cli-defaults.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "grok": {
                        "model": "grok-4.7",
                        "effort": "high",
                        "efforts": {"grok-4.7": "high", "grok-4.6": "medium"},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    def effort(options: dict[str, ProviderOption], document: MemberFile | None = None) -> object:
        result, applied = apply_member(document, "task", "grok", options, frozenset())
        assert ("effort (CLI default)" in applied) == (
            result.get("effort") != options.get("effort")
        )
        return result.get("effort")

    assert effort({}) == "high"
    assert effort({"model": "grok-4.6"}) == "medium"
    # An explicit level wins; an unknown model or a level the App disallows stays unset.
    assert effort({"effort": "low"}) == "low"
    assert effort({"model": "other"}) is None
    document = MemberFile.model_validate(
        {
            "version": 1,
            "clis": {"grok": {"models": {"grok-4.6": {"efforts": ["low"]}}}},
            "modes": {},
        }
    )
    assert effort({"model": "grok-4.6"}, document) is None


def test_cached_model_does_not_select_deepseek_route_or_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "cli-defaults.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "deepseek": {"model": "deepseek-flash"},
                    "pi": {"model": "pi-default"},
                },
            }
        ),
        encoding="utf-8",
    )
    account = {"provider": "deepseek-account", "stored_credentials": True}
    document = MemberFile.model_validate(
        {
            "version": 1,
            "clis": {
                "deepseek": {"models": {"deepseek-flash": {"options": account}}},
                "pi": {
                    "models": {
                        "pi-default": {"options": {"provider": "openrouter", "tools": "read"}}
                    }
                },
            },
            "modes": {
                "task": {
                    "deepseek": {
                        "models": [],
                        "overrides": {
                            "deepseek-flash": {
                                "options": {**account, "permission_mode": "read-only"}
                            }
                        },
                    },
                    "pi": {"models": []},
                },
                "discussion": {
                    "deepseek": {
                        "models": [],
                        "overrides": {
                            "deepseek-flash": {"options": {"permission_mode": "read-only"}}
                        },
                    }
                },
            },
        }
    )
    assert document.apply("task", "deepseek", {}, frozenset()) == (
        {"stored_credentials": False},
        ["stored_credentials"],
    )
    assert document.apply("task", "deepseek", {"stored_credentials": True}, frozenset()) == (
        {"stored_credentials": True},
        [],
    )
    assert document.apply("task", "deepseek", {"model": "deepseek-flash"}, frozenset()) == (
        {"model": "deepseek-flash", **account, "permission_mode": "read-only"},
        ["provider", "stored_credentials", "permission_mode"],
    )
    assert document.apply("discussion", "deepseek", {"model": "deepseek-flash"}, frozenset()) == (
        {"model": "deepseek-flash", "permission_mode": "read-only"},
        ["permission_mode"],
    )
    assert document.apply(
        "task", "deepseek", {"model": "deepseek-flash", "provider": "gateway"}, frozenset()
    ) == (
        {"model": "deepseek-flash", "provider": "gateway", "permission_mode": "read-only"},
        ["permission_mode"],
    )
    for saved_options in (
        {"provider": "deepseek-account"},
        {"stored_credentials": False},
        {"provider": "deepseek-official", "stored_credentials": False},
    ):
        disabled = MemberFile.model_validate(
            {
                "version": 1,
                "clis": {"deepseek": {"models": {"deepseek-flash": {"options": saved_options}}}},
                "modes": {},
            }
        )
        assert disabled.apply("task", "deepseek", {}, frozenset()) == (
            {"stored_credentials": False},
            ["stored_credentials"],
        )
    for saved_options in (
        {"provider": "deepseek-official"},
        {"provider": "gateway", "stored_credentials": True},
        {},
    ):
        other = MemberFile.model_validate(
            {
                "version": 1,
                "clis": {"deepseek": {"models": {"deepseek-flash": {"options": saved_options}}}},
                "modes": {},
            }
        )
        assert other.apply("task", "deepseek", {}, frozenset()) == ({}, [])
    assert document.apply("task", "pi", {}, frozenset()) == (
        {"provider": "openrouter"},
        ["provider"],
    )


def test_cached_native_model_does_not_transfer_execution_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    permissions = {
        "dangerously_bypass_approvals_and_sandbox": True,
        "sandbox": "danger-full-access",
    }
    configured = {"effort": "high", "options": permissions}
    document = MemberFile.model_validate(
        {"version": 1, "clis": {"codex": {"models": {"cached-A": configured}}}, "modes": {}}
    )
    (tmp_path / "cli-defaults.json").write_text(
        json.dumps({"version": 1, "clis": {"codex": {"model": "cached-A"}}}), encoding="utf-8"
    )
    # The CLI may now use model B. A cache entry cannot transfer A's execution authority.
    assert document.apply("task", "codex", {}, frozenset()) == (
        {"effort": "high"},
        ["effort"],
    )
    assert document.apply("task", "codex", {"sandbox": "workspace-write"}, frozenset()) == (
        {"sandbox": "workspace-write", "effort": "high"},
        ["effort"],
    )
    explicit = {"model": "cached-A", "effort": "high", **permissions}
    assert document.apply("task", "codex", {"model": "cached-A"}, frozenset()) == (
        explicit,
        ["effort", "dangerously_bypass_approvals_and_sandbox", "sandbox"],
    )
    document.defaults = {"task": {"codex": "cached-A"}}
    assert document.apply("task", "codex", {}, frozenset()) == (
        explicit,
        ["model", "effort", "dangerously_bypass_approvals_and_sandbox", "sandbox"],
    )

    # false can turn the sandbox off; it is execution control, not a harmless default.
    document = MemberFile.model_validate(
        {
            "version": 1,
            "clis": {"antigravity": {"models": {"cached-A": {"options": {"sandbox": False}}}}},
            "modes": {},
        }
    )
    (tmp_path / "cli-defaults.json").write_text(
        json.dumps({"clis": {"antigravity": {"model": "cached-A"}}}), encoding="utf-8"
    )
    assert document.apply("task", "antigravity", {}, frozenset()) == ({}, [])


def test_cli_permission_tier_applies_to_any_model_unless_the_caller_chose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    assert read_permissions() is None
    (tmp_path / "permissions.json").write_text('{"version": 1, "clis": {"x": "auto"}}')
    with pytest.raises(PermissionFileError):
        read_permissions()
    (tmp_path / "permissions.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {"codex": "auto", "claude": "full", "pi": "auto", "antigravity": "auto"},
            }
        )
    )
    tiers = read_permissions()
    assert tiers is not None
    # ZCode advertises auto but rejects every tool in that unimplemented native mode.
    assert apply_member(None, "task", "zcode", {}, frozenset(), permissions=tiers) == (
        {"permission_mode": "yolo"},
        ["permission_mode"],
    )
    # Antigravity ACP lets agy review automatically and send remaining requests to the boss.
    assert apply_member(None, "task", "antigravity", {}, frozenset(), permissions=tiers) == (
        {"mode": "auto"},
        ["mode"],
    )
    # The App shows such a CLI as full whatever was saved; one with a real choice keeps its tier.
    listed = list_members(frozenset(), Host()).permissions
    assert listed["antigravity"] == "auto" and listed["zcode"] == "full"
    assert listed["grok"] == "full"
    document = MemberFile.model_validate(
        {
            "version": 1,
            "clis": {"codex": {"models": {"m": {"options": {"sandbox": "read-only"}}}}},
            "modes": {"task": {"codex": {"models": []}}},
        }
    )
    # No model (CLI default) and a model the App never listed both get the tier.
    for options in ({}, {"model": "unlisted"}):
        assert apply_member(document, "task", "codex", options, frozenset(), permissions=tiers)[
            1
        ] == ["approve_for_me"]
    # The tier replaces a saved model permission option rather than mixing with it.
    assert apply_member(
        document, "task", "codex", {"model": "m"}, frozenset(), permissions=tiers
    ) == ({"model": "m", "approve_for_me": True}, ["approve_for_me"])
    # A caller's own permission option keeps the tier out; restricted runs take none.
    assert apply_member(
        document, "task", "codex", {"sandbox": "workspace-write"}, frozenset(), permissions=tiers
    ) == ({"sandbox": "workspace-write"}, [])
    # A caller's read-only sandbox does not pick up a saved model approve_for_me either.
    document.clis["codex"].models["m"].options = {"approve_for_me": True}
    assert apply_member(
        document, "task", "codex", {"model": "m", "sandbox": "read-only"}, frozenset()
    ) == ({"model": "m", "sandbox": "read-only"}, [])
    assert apply_member(None, "discussion", "claude", {}, frozenset(), permissions=tiers) == (
        {"permission_mode": "bypassPermissions", "permission_fallback": "auto"},
        ["permission_mode", "permission_fallback"],
    )
    # Pi has no approval step; a CLI missing from the file, or no file, runs "full".
    assert apply_member(None, "task", "pi", {}, frozenset(), permissions=tiers) == ({}, [])
    assert apply_member(None, "task", "grok", {}, frozenset(), permissions=tiers) == (
        {"permission_mode": "bypassPermissions"},
        ["permission_mode"],
    )
    assert apply_member(
        None, "task", "codex", {}, frozenset(), permissions=PermissionFile(version=1)
    ) == (
        {"dangerously_bypass_approvals_and_sandbox": True},
        ["dangerously_bypass_approvals_and_sandbox"],
    )


def test_unavailable_seat_offers_a_replacement_the_boss_can_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "grok": {"models": {"shared": {}}},
                    "pi": {"models": {"shared": {}, "other": {}}},
                },
                "modes": {
                    "task": {
                        "grok": {"models": ["shared"], "default": "shared"},
                        "pi": {"models": ["shared", "other"], "default": "other"},
                    }
                },
            }
        )
    )
    (tmp_path / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {
                    "correctness-reviewer": {"provider": "grok", "model": "shared"},
                    "security-reviewer": {"provider": "grok", "model": "only-here"},
                    "correctness-reviewer-easy": {"provider": "pi", "model": "shared"},
                },
            }
        )
    )
    seats = list_members(frozenset({"grok"}), Host("claude")).review

    same_model = seats["review-main"].replacement
    assert same_model is not None
    assert same_model.provider == "pi" and same_model.provider_options == {"model": "shared"}
    other_model = seats["review-verify"].replacement
    assert other_model is not None
    assert other_model.provider == "pi" and other_model.provider_options == {}
    assert seats["review-quick"].available is None
    assert seats["review-quick"].replacement is None
    # A CLI disabled for private tasks runs for no seat, though seats may pick unlisted models.
    (tmp_path / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "local": {"review-main": {"provider": "codex", "model": "chosen"}},
            }
        )
    )
    disabled = list_members(frozenset({"grok"}), Host("claude")).review["review-main"]
    assert disabled.available is False and disabled.reason == "CLI is disabled in the App"
    assert disabled.replacement is not None and disabled.replacement.provider == "pi"
    document = read_members()
    assert document is not None
    with pytest.raises(ValueError, match="not allowed in task"):
        document.apply("task", "codex", {"model": "chosen"}, frozenset(), seat=frozenset({"model"}))
    options, _ = document.apply(
        "task", "pi", {"model": "unlisted"}, frozenset(), seat=frozenset({"model"})
    )
    assert options["model"] == "unlisted"


@pytest.mark.parametrize("with_snapshot", [False, True], ids=["legacy", "disabled-snapshot"])
def test_disabled_cli_stays_out_of_both_scenes_and_orchestration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_snapshot: bool
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    scene = {"models": ["shared"], "default": "shared"}
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {"codex": {"models": {"shared": {}}}, "pi": {"models": {"shared": {}}}},
                "modes": {"task": {"pi": scene}, "discussion": {"pi": scene}},
            }
        )
    )
    if with_snapshot:
        (tmp_path / "members-disabled.json").write_text(
            json.dumps({"version": 1, "providers": {"codex": {"task": scene, "discussion": scene}}})
        )

    doc = read_members()
    assert doc is not None and "codex" in doc.clis
    assert not cli_confirmed(doc, "codex")
    assert cli_confirmed(doc, "pi")
    for mode in ("task", "discussion"):
        assert doc.apply(mode, "pi", {}, frozenset())[0]["model"] == "shared"
        with pytest.raises(ValueError, match=f"not allowed in {mode}"):
            doc.apply(mode, "codex", {"model": "shared"}, frozenset())
        with pytest.raises(ValueError, match="disabled in the App"):
            doc.apply(mode, "codex", {"model": "shared"}, frozenset(), scenario=False)

    host = Host("claude")
    ordinary = list_members(frozenset(), host)
    assert {member.provider for member in ordinary.members} == {"pi"}
    write_group_seats(
        tmp_path / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "worker": {"easy": {"provider": "codex", "model": "shared"}},
        },
    )
    orchestrated = list_members(frozenset(), host)
    assert {member.provider for member in orchestrated.members} == {"pi"}
    seat = orchestrated.orchestration.worker["easy"]
    assert seat.available is False and seat.reason == "CLI is disabled in the App"
    assert seat.replacement is not None and seat.replacement.provider == "pi"


def test_missing_clis_mark_members_and_seats_without_replacing_native_seats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    providers = ("grok", "pi", "claude", "codebuddy")
    missing = {"grok", "pi", "claude"}
    calls: dict[str, int] = {}

    def installed(adapter: AdapterHooks) -> bool:
        calls[adapter.name] = calls.get(adapter.name, 0) + 1
        return adapter.name not in missing

    monkeypatch.setattr(AdapterHooks, "is_installed", installed)
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {p: {"models": {"shared": {}}} for p in providers},
                "modes": {
                    "task": {
                        p: {"models": ["shared"] if p == "grok" else [], "default": "shared"}
                        for p in providers
                    }
                },
            }
        )
    )
    unlisted = {"provider": "grok", "model": "unlisted"}
    shared = {"provider": "pi", "model": "shared"}
    native = {"provider": "claude", "model": "shared"}
    (tmp_path / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {
                    "correctness-reviewer": unlisted,
                    "security-reviewer": shared,
                    "correctness-reviewer-easy": native,
                },
            }
        )
    )
    write_group_seats(
        tmp_path / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "explorer": {"easy": unlisted, "hard": native},
            "worker": {"hard": shared},
            "custom_seats": [
                _custom_seat("s-ui", shared["provider"], "write", model=shared["model"])
            ],
            "image_generation": shared,
        },
    )
    result = list_members(frozenset({"claude"}), Host("claude"))
    assert calls == dict.fromkeys(providers, 1)
    assert all(m.modes == ["discussion"] for m in result.members)
    for member in result.members:
        assert member.error == ("CLI is not installed" if member.provider in missing else None)
    unavailable = [
        result.review["review-main"],
        result.review["review-verify"],
        result.orchestration.explorer["easy"],
        result.orchestration.worker["hard"],
        result.orchestration.custom_seats["s-ui"],
        result.orchestration.image_generation["image-generator"],
    ]
    for seat in unavailable:
        assert seat.available is False and seat.reason == "CLI is not installed"
        # Hidden task defaults cannot be offered as a fallback for a missing CLI.
        if seat.model == "shared":
            assert seat.replacement is not None and seat.replacement.provider == "codebuddy"
        else:
            assert seat.replacement is None
        assert not missing.intersection(seat.alternatives)
    for seat in (result.review["review-quick"], result.orchestration.explorer["hard"]):
        assert seat.native is True and seat.available is None and seat.reason is None
        assert seat.replacement is None
    # A later call resolves afresh, so installing a CLI repairs members and seats immediately.
    missing.clear()
    calls.clear()
    refreshed = list_members(frozenset(), Host())
    assert all(member.error is None for member in refreshed.members)
    assert all(seat.available is None for seat in refreshed.review.values())
    assert refreshed.orchestration.image_generation["image-generator"].available is None
    assert calls == dict.fromkeys(providers, 1)


def test_member_list_merges_modes_defaults_and_wildcards_in_member_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {"models": {"shared": {}}},
                    "pi": {"models": {"shared": {}}},
                    "grok": {"models": {"alone": {}}},
                    "codex": {"models": {"last": {}}},
                },
                "modes": {
                    "task": {
                        "claude": {"models": ["shared"], "default": "shared"},
                        "pi": {"models": [], "default": "shared"},
                        "grok": {"models": ["alone"]},
                    },
                    "discussion": {
                        "claude": {"models": ["shared"], "default": "shared"},
                        "pi": {"models": []},
                        "codex": {"models": ["last"]},
                    },
                },
            }
        )
    )
    result = list_members(frozenset({"claude", "grok"}), Host("claude"))
    assert result.restricted == ["task", "discussion"]
    assert [(member.provider, member.model) for member in result.members] == [
        ("claude", "shared"),
        ("pi", "shared"),
        ("pi", "*"),
        ("grok", "alone"),
        ("codex", "last"),
    ]
    claude, pi, wildcard, denied, discussion_only = result.members
    assert claude.modes == ["discussion"] and claude.default is True
    assert pi.modes is None and pi.default == ["task"]
    assert wildcard.modes is None and wildcard.default is None
    assert denied.modes == [] and denied.default is None
    assert discussion_only.modes == ["discussion"]
    # The same wildcard becomes discussion-only when its CLI is excluded from tasks.
    wildcard = next(
        member for member in list_members(frozenset({"pi"}), Host()).members if member.model == "*"
    )
    assert wildcard.modes == ["discussion"]


@pytest.mark.parametrize(
    ("restricted_mode", "override"),
    [
        ("task", {"effort": "medium"}),
        ("discussion", {"effort": "medium"}),
        ("discussion", {"options": {"unknown": True}}),
    ],
)
def test_member_list_keeps_mode_settings_and_expands_only_missing_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    restricted_mode: str,
    override: dict[str, object],
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    providers = ("pi", "claude")
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    provider: {"models": {"chosen": {"effort": "high"}}} for provider in providers
                },
                "modes": {
                    restricted_mode: {
                        provider: {
                            "models": [],
                            "default": "chosen",
                            "overrides": {"chosen": override},
                        }
                        for provider in providers
                    }
                },
            }
        )
    )
    listed = list_members(frozenset({"claude"}), Host("claude"))
    assert listed.restricted == [restricted_mode]
    assert len(listed.members) == 6  # Each CLI has two effective model settings and a wildcard.
    for provider in providers:
        task, discussion, wildcard = [
            member for member in listed.members if member.provider == provider
        ]
        assert task.modes == ([] if provider == "claude" else ["task"])
        assert discussion.modes == ["discussion"]
        assert task.error is None
        assert (discussion.error is not None) == ("options" in override)
        configured, other = (task, discussion) if restricted_mode == "task" else (discussion, task)
        assert configured.model_dump().items() >= override.items()
        assert configured.default == [restricted_mode] and other.default is None
        # Only the wildcard lacks an entry in the unrestricted mode, so it can expand.
        assert wildcard.model == "*"
        assert wildcard.modes == (["discussion"] if provider == "claude" else None)
        assert wildcard.default is None


def test_cooling_clis_disable_seats_and_filter_replacements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    models = {"grok": "shared", "pi": "shared", "codebuddy": "other", "claude": "shared"}
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {p: {"models": {model: {}}} for p, model in models.items()},
                "modes": {
                    "task": {
                        p: {"models": [model], "default": model} for p, model in models.items()
                    }
                },
            }
        )
    )
    (tmp_path / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {
                    "correctness-reviewer": {"provider": "grok", "model": "shared"},
                    "security-reviewer": {"provider": "claude", "model": "shared"},
                },
            }
        )
    )
    from datetime import UTC, datetime, timedelta

    for provider in ("grok", "pi", "claude"):
        provider_health.record(
            tmp_path, provider, "quota", "shared", datetime.now(UTC) + timedelta(hours=1)
        )
    host = Host("claude")
    result = list_members(frozenset(), host)
    cooled = result.review["review-main"]
    assert cooled.available is False and "quota" in (cooled.reason or "")
    until = provider_health.active(tmp_path)[("grok", None, "shared")]["until"]
    assert until is not None and until in (cooled.reason or "")
    assert cooled.alternatives == []
    assert cooled.replacement is not None and cooled.replacement.provider == "codebuddy"
    assert result.review["review-verify"].native is True
    assert result.review["review-verify"].available is False

    write_group_seats(
        tmp_path / "orchestration.json",
        {
            "version": 1,
            "preset": "split",
            "worker": {
                "easy": {"provider": "grok", "model": "shared"},
                "hard": {"provider": "grok", "model": "other"},
            },
            "image_generation": {"provider": "grok", "model": "shared"},
        },
    )
    document = json.loads((tmp_path / "members.json").read_text())
    document["clis"]["grok"]["models"]["other"] = {}
    document["modes"]["task"]["grok"]["models"].append("other")
    (tmp_path / "members.json").write_text(json.dumps(document))
    result = list_members(frozenset(), host)
    assert result.orchestration.worker["easy"].available is False
    assert result.orchestration.worker["hard"].available is None
    image = result.orchestration.image_generation["image-generator"]
    assert image.available is False and image.replacement is None
    assert all(m.modes == ["discussion"] for m in result.members)
    provider_health.clear(tmp_path, "pi")
    image = list_members(frozenset(), host).orchestration.image_generation["image-generator"]
    assert image.replacement is not None
    assert image.replacement.provider == "pi"
    assert image.replacement.provider_options == {"model": "shared"}


def _custom_seat(seat_id: str, provider: str, access: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": seat_id,
        "kind": "custom",
        "role": f"role {seat_id}",
        "description": f"role {seat_id}",
        "provider": provider,
        "model": "shared",
        "access": access,
        "difficulty": "hard",
        **extra,
    }


def _image_seat(seat_id: str, provider: str, specialty: str) -> dict[str, Any]:
    seat = _custom_seat(seat_id, provider, "write", kind="image", role=specialty)
    seat["description"] = specialty
    del seat["difficulty"]
    return seat


def _write_seats(root: Path, seats: list[dict[str, Any]], **extra: Any) -> None:
    (root / "seats.json").write_text(
        json.dumps({"version": 1, "picker": "decision", "seats": seats, **extra})
    )


def test_custom_seats_share_the_catalog_for_each_dispatch_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave import provider_health

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    seat = {"provider": "grok", "model": "shared"}
    roles: dict[str, Any] = {
        "version": 1,
        "preset": "split",
        "explorer": {"easy": seat},
        "worker": {"hard": seat},
        "image_generation": {"provider": "pi", "model": "shared"},
    }
    orchestration = tmp_path / "orchestration.json"
    orchestration.write_text(json.dumps(roles))
    host = Host("codex", "env", "codex")
    before = list_members(frozenset(), host).model_dump()
    seats = [
        _custom_seat("write-hard", "grok", "write", effort="high"),
        _custom_seat("write-cooling", "pi", "write"),
        _custom_seat("read-native", "codex", "read", difficulty="easy"),
        _image_seat("image-generator", "grok", "漫画风格"),
        _image_seat("s-anime", "grok", "二次元"),
    ]
    _write_seats(tmp_path, seats)
    for mode in ("split", "parallel", "custom", "decision"):
        orchestration.write_text(json.dumps(roles | {"preset": mode}))
        assert list_members(frozenset(), host).orchestration.custom_seats
    assert not before["orchestration"]["custom_seats"]
    orchestration.write_text(json.dumps(roles | {"preset": "decision"}))
    provider_health.record(
        tmp_path, "pi", "quota", "shared", datetime.now(UTC) + timedelta(hours=1)
    )
    result = list_members(frozenset(), host)
    status = result.orchestration
    assert status.enabled and result.orchestration_error is None
    dumped = status.model_dump()
    assert "explorer" in dumped and "worker" in dumped and dumped["scopes"]
    assert list(status.custom_seats) == ["write-hard", "write-cooling", "read-native"]
    # Every image card is listed by id, the added one as the first.
    assert list(status.image_generation) == ["image-generator", "s-anime"]
    assert status.image_generation["s-anime"].role == "二次元"
    drawing = status.image_generation["image-generator"]
    assert (drawing.kind, drawing.role, drawing.access, drawing.difficulty) == (
        "image",
        "漫画风格",
        "write",
        None,
    )
    ready = status.custom_seats["write-hard"]
    assert (ready.kind, ready.role, ready.description, ready.access, ready.difficulty) == (
        "custom",
        "role write-hard",
        "role write-hard",
        "write",
        "hard",
    )
    assert "tags" not in ready.model_dump()
    assert ready.effort == "high" and ready.available is None and ready.native is None
    cooling = status.custom_seats["write-cooling"]
    assert cooling.available is False and "quota" in (cooling.reason or "")
    assert status.custom_seats["read-native"].native is True
    # The App's effective mode decides, row by row; an old connection has no row to read.
    orchestration.write_text(
        json.dumps(roles | {"preset": "split", "effective_apps": {"codex": "decision"}})
    )
    assert list_members(frozenset(), host).orchestration.custom_seats
    assert not list_members(frozenset(), Host("grok", "env", "grok")).orchestration.custom_seats
    assert not list_members(frozenset(), Host("codex", "env")).orchestration.custom_seats


def test_seats_file_is_empty_when_missing_and_reported_when_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    host = Host("codex", "env", "codex")
    assert task_seats(host) is None
    (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "decision"}))
    # Legacy decision presets do not opt a user into sending briefs externally.
    (tmp_path / "decision-seats.json").write_text('{"version":1,"decision_provider":"openai"}')
    assert task_seats(host) == {}
    listed = list_members(frozenset(), host)
    assert listed.orchestration.enabled and listed.orchestration_error is None
    assert listed.orchestration.custom_seats == {}
    assert listed.orchestration.picker == "boss"
    assert (
        not (tmp_path / "seats.json").exists() and not (tmp_path / "decision-model.json").exists()
    )
    path = tmp_path / "seats.json"
    for content in (
        "{broken",
        json.dumps({"version": 2}),
        # A review role name would be taken for the review seat.
        json.dumps(
            {
                "version": 1,
                "seats": [_custom_seat("security-reviewer", "grok", "read")],
            }
        ),
    ):
        path.write_text(content)
        with pytest.raises(SeatsFileError, match="Invalid seats.json"):
            task_seats(host)
        assert role_seat("anything", host) is None
        listed = list_members(frozenset(), host)
        assert "Invalid seats.json" in (listed.orchestration_error or "")
        assert not listed.orchestration.enabled
        # Fixed seats and review roles keep working while the file is reported.
        assert role_seat("explorer-easy", host) is None
        with pytest.raises(SeatsFileError):
            validate_task_seat("anything", host)


def test_custom_seat_names_resolve_only_while_effective(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    host = Host("claude", "env", "claude")
    seat = {"provider": "grok", "model": "fixed"}
    roles: dict[str, Any] = {
        "version": 1,
        "preset": "split",
        "explorer": {"easy": seat},
        "image_generation": {"provider": "pi", "model": "img"},
    }
    (tmp_path / "orchestration.json").write_text(json.dumps(roles))
    _write_seats(tmp_path, [_custom_seat("mine", "grok", "read", effort="low")])
    for preset in ("split", "decision", "custom"):
        (tmp_path / "orchestration.json").write_text(json.dumps(roles | {"preset": preset}))
        validate_task_seat("mine", host)
        validate_task_seat("explorer-easy", host)
        with pytest.raises(MemberFileError, match="does not exist"):
            validate_task_seat("gone", host)
        # Bindings in the old file are ignored.
        assert role_seat("explorer-easy", host) is None
        assert role_seat("image-generator", host) is None
        assert role_seat("mine", host, required=True) == ReviewSeat(
            provider="grok", model="shared", effort="low"
        )
    # Deleting the seat in the App makes the name unknown at once.
    _write_seats(tmp_path, [])
    with pytest.raises(MemberFileError, match="does not exist"):
        validate_task_seat("mine", host)
    assert role_seat("mine", host) is None


@pytest.mark.parametrize(
    "orchestration",
    [None, "off", "meetings", "split", "parallel", {"codex": "off"}, {"codex": "split"}],
)
def test_custom_seats_follow_host_dispatch_availability(
    orchestration: str | dict[str, str] | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    host = Host("codex", "env", "codex")
    fixed = {"provider": "grok", "model": "shared"}
    roles: dict[str, Any] = {"version": 1, "worker": {"hard": fixed}}
    if isinstance(orchestration, dict):
        roles |= {"preset": "off", "effective_apps": orchestration}
    elif orchestration is not None:
        roles["preset"] = orchestration
    if orchestration is not None:
        (tmp_path / "orchestration.json").write_text(json.dumps(roles))
    _write_seats(tmp_path, [_custom_seat("mine", "grok", "write")])
    enabled = orchestration in ("split", "parallel", {"codex": "split"})
    assert bool(list_members(frozenset(), host).orchestration.custom_seats) == enabled
    assert bool(role_seat("mine", host)) == enabled
    # A legacy decision preset enables dispatch as split.
    roles |= {"preset": "off", "effective_apps": {"codex": "decision"}}
    (tmp_path / "orchestration.json").write_text(json.dumps(roles))
    assert list(list_members(frozenset(), host).orchestration.custom_seats) == ["mine"]
    validate_task_seat("mine", host)


def test_seat_ids_of_the_fixed_catalog_and_auto_are_reserved() -> None:
    for reserved in ("worker-easy", "image-generator", "auto"):
        with pytest.raises(ValidationError, match="reserved"):
            SeatsFile.model_validate(
                {"version": 1, "seats": [_custom_seat(reserved, "grok", "read")]}
            )


def test_a_card_is_the_seats_of_one_kind_and_role_one_per_difficulty() -> None:
    def seat(seat_id: str, **extra: Any) -> dict[str, Any]:
        return _custom_seat(seat_id, "grok", "read") | extra

    def file(*seats: dict[str, Any]) -> SeatsFile:
        return SeatsFile.model_validate({"version": 1, "seats": list(seats)})

    group = {"kind": "explorer", "role": "通用探索", "description": "读代码和材料"}
    assert (
        len(
            file(
                seat("explorer-hard", **group), seat("explorer-easy", **group, difficulty="easy")
            ).seats
        )
        == 2
    )
    # One seat per difficulty on a card; a group has one role; a group keeps its access.
    with pytest.raises(ValidationError, match="one seat per difficulty"):
        file(seat("explorer-hard", **group), seat("explorer-easy", **group))
    with pytest.raises(ValidationError, match="has one role"):
        file(
            seat("explorer-hard", **group),
            seat("explorer-easy", **group | {"role": "探索"}, difficulty="easy"),
        )
    with pytest.raises(ValidationError, match="read-only by its group"):
        file(seat("explorer-hard", **group, access="write"))
    # Custom specialties are a card each, whatever their access.
    custom = {"kind": "custom", "description": "x"}
    file(seat("a", **custom, role="x"), seat("b", **custom, role="y", access="write"))
    with pytest.raises(ValidationError, match="kind must be"):
        file(seat("a", kind="gardening"))
    with pytest.raises(
        ValidationError, match="older specialty group.*change their kind to 'custom'"
    ):
        file(seat("worker-writing-easy", kind="worker_writing"))
    bad_fields: list[dict[str, Any]] = [
        {"description": " "},
        {"description": "x" * 201},
        {"role": "x" * 41},
        {"tags": []},
    ]
    for bad in bad_fields:
        with pytest.raises(ValidationError):
            file(seat("a", **bad))
    assert file(seat("a", description="x" * 200)).seats[0].description == "x" * 200


def test_image_seats_are_write_only_without_difficulty_and_named_apart() -> None:
    def file(*seats: dict[str, Any]) -> SeatsFile:
        return SeatsFile.model_validate({"version": 1, "seats": list(seats)})

    comic = _image_seat("image-generator", "grok", "漫画风格")
    assert file(comic).seats[0].difficulty is None
    # Added image cards take random ids, each card its own name; `image-generator` is not needed.
    anime = _image_seat("s-1a2b3c", "grok", "二次元")
    assert file(comic, anime).image_ids() == {"image-generator", "s-1a2b3c"}
    assert file(anime).image_ids() == {"s-1a2b3c"}
    with pytest.raises(ValidationError, match="one seat per difficulty"):
        file(comic, anime | {"role": "漫画风格"})
    with pytest.raises(ValidationError, match="unique"):
        file(comic, anime | {"id": "image-generator"})
    for taken in ("auto", "worker-hard", "explorer-easy"):
        with pytest.raises(ValidationError, match="reserved"):
            file(anime | {"id": taken})
    # A custom card still may not take the image card's kept id.
    with pytest.raises(ValidationError, match="reserved"):
        file(_custom_seat("image-generator", "grok", "write"))
    with pytest.raises(ValidationError, match="no difficulty"):
        file(comic | {"difficulty": "easy"})
    with pytest.raises(ValidationError, match="no difficulty"):
        file(comic | {"access": "read"})
    # Every other kind needs one.
    with pytest.raises(ValidationError, match="needs a difficulty"):
        file({k: v for k, v in _custom_seat("a", "grok", "read").items() if k != "difficulty"})


@pytest.mark.parametrize(
    ("text", "accepted"),
    [
        ("写代码 and code 🚀", True),
        ("  数据库迁移　", True),  # white space at the ends is trimmed
        ("a b", True),  # an ordinary space inside stays
        ("a­b", False),  # soft hyphen
        ("ab", False),  # private use
        ("a\U000f0000b", False),
        ("a​b", False),  # zero width space
        ("a⁦b", False),
        ("a﻿b", False),
        ("a b", False),  # white space other than the ordinary space, inside
        ("a　b", False),
        ("a\nb", False),
        ("a\x1fb", False),
        ("\x1fab", False),  # control characters are not white space to trim
        ("a\x85b", False),
        ("a\ud800b", False),  # a lone surrogate
        ("a⁥b", True),  # only what the table names
    ],
)
def test_decision_seat_text_follows_the_table_the_app_checks_too(text: str, accepted: bool) -> None:
    seat = _custom_seat("s-1", "grok", "write", role=text, description=text)
    if accepted:
        assert SeatsFile.model_validate({"version": 1, "seats": [seat]}).seats
    else:
        with pytest.raises(ValueError, match="printable characters"):
            SeatsFile.model_validate({"version": 1, "seats": [seat]})


def test_custom_card_ignores_legacy_access_and_allows_omission() -> None:
    both = [
        _custom_seat("s-1", "grok", "read", role="迁移", difficulty="easy"),
        _custom_seat("s-2", "grok", "write", role="迁移", difficulty="hard"),
    ]
    assert len(SeatsFile.model_validate({"version": 1, "seats": both}).seats) == 2
    del both[1]["access"]
    assert len(SeatsFile.model_validate({"version": 1, "seats": both}).seats) == 2


def test_an_image_seat_may_say_null_for_its_difficulty_and_others_may_not() -> None:
    image = {**_image_seat("image-generator", "grok", "写实"), "difficulty": None}
    assert SeatsFile.model_validate({"version": 1, "seats": [image]}).seats
    with pytest.raises(ValueError, match="needs a difficulty"):
        SeatsFile.model_validate(
            {"version": 1, "seats": [{**_custom_seat("s-2", "grok", "write"), "difficulty": None}]}
        )


def test_seat_fallback_duplicates_invalidate_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    seat = {
        "provider": "grok",
        "model": "shared",
        "fallbacks": [{"provider": "grok", "model": "shared", "effort": "high"}],
    }
    (tmp_path / "review.json").write_text(
        json.dumps({"version": 1, "seats": {"correctness-reviewer": seat}})
    )
    assert list_members(frozenset(), Host()).review_error is not None
    write_group_seats(
        tmp_path / "orchestration.json", {"version": 1, "preset": "split", "worker": {"easy": seat}}
    )
    assert list_members(frozenset(), Host()).orchestration_error is not None
    (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "decision"}))
    _write_seats(tmp_path, [_custom_seat("own", "grok", "read", fallbacks=seat["fallbacks"])])
    assert list_members(frozenset(), Host()).orchestration_error is not None


def test_native_seat_respects_model_pool_before_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "codex": {
                        "models": {"allowed": {}, "blocked": {}},
                        "allowed_models": ["allowed"],
                    }
                },
                "modes": {},
            }
        )
    )
    (tmp_path / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {
                    "correctness-reviewer": {
                        "provider": "codex",
                        "model": "blocked",
                        "fallbacks": [{"provider": "codex", "model": "allowed", "effort": "high"}],
                    },
                },
            }
        )
    )
    status = list_members(frozenset(), Host("codex", "env")).review["review-main"]
    assert status.model == "allowed" and status.fallback_position == 1 and status.native
    from agentnave.members import role_seat
    from agentnave.seat_fallbacks import select

    host = Host("codex", "env")
    configured = role_seat("correctness-reviewer", host)
    assert configured is not None
    chosen, receipt = select(configured, host, frozenset(), None)
    assert chosen.model == "allowed" and receipt is not None
    assert "not allowed" in receipt["skipped"][0]["reason"]


def test_decision_random_candidates_flag_and_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import provider_health
    from agentnave.members import role_seat
    from agentnave.seat_fallbacks import select
    from agentnave.seats import (
        SeatsFileError,
        read_seats,
    )

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    host = Host("codex", "env")
    seat = _custom_seat(
        "own",
        "claude",
        "write",
        fallbacks=[
            {"provider": "grok", "model": "g-1", "effort": "low"},
            {"provider": "claude", "model": "c-2"},
        ],
    )
    (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "decision"}))
    _write_seats(tmp_path, [seat])
    assert read_seats() is not None and not read_seats().random_candidates
    for bad in (1, "true", None):
        (tmp_path / "seats.json").write_text(
            json.dumps({"version": 1, "random_candidates": bad, "seats": [seat]})
        )
        with pytest.raises(SeatsFileError):
            read_seats()
    (tmp_path / "seats.json").write_text(
        json.dumps({"version": 1, "random_candidates": True, "seats": [seat]})
    )
    assert read_seats().random_candidates is True
    (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "split"}))
    assert read_seats().random_candidates is True
    (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "decision"}))

    # list_members stays deterministic even while random_candidates is enabled.
    listed = list_members(frozenset({"codex"}), host)
    assert listed.orchestration.custom_seats["own"].model == "shared"
    assert listed.orchestration.custom_seats["own"].fallback_position is None

    configured = role_seat("own", host)
    assert configured is not None
    provider_health.record(tmp_path, "grok", "quota", "g-1")
    seen_counts: list[int] = []
    first, first_receipt = select(
        configured,
        host,
        frozenset({"codex"}),
        randomize=True,
        randrange=lambda n: (seen_counts.append(n), 0)[1],
    )
    second, second_receipt = select(
        configured,
        host,
        frozenset({"codex"}),
        randomize=True,
        randrange=lambda n: (seen_counts.append(n), 1)[1],
    )
    assert seen_counts == [2, 2]
    assert first.model == "shared" and second.model == "c-2"
    assert first_receipt is not None and first_receipt.get("random") is True
    assert first_receipt["position"] == 0 and first_receipt["skipped"][0].get("model") == "g-1"
    assert second_receipt is not None and second_receipt.get("random") is True
    assert second_receipt["position"] == 2

    # Weights widen a candidate's share of the draw; nothing in use is ever avoided, so the same
    # candidate may come up draw after draw.
    weighted = configured.model_copy(
        update={
            "weight": 3,
            "fallbacks": [
                configured.fallbacks[0],
                configured.fallbacks[1].model_copy(update={"weight": 2}),
            ],
        }
    )
    totals: list[int] = []
    picks = [
        select(
            weighted,
            host,
            frozenset({"codex"}),
            randomize=True,
            randrange=lambda total, roll=roll: (totals.append(total), roll)[1],
        )
        for roll in range(5)
    ]
    assert totals == [5] * 5
    assert [chosen.model for chosen, _ in picks] == ["shared"] * 3 + ["c-2"] * 2
    assert all(receipt is not None and receipt.get("random") is True for _, receipt in picks)
    # The receipt names no weight or share, so the boss never weighs the draw again.
    assert all(
        receipt is not None and set(receipt) == {"position", "skipped", "random", "note"}
        for _, receipt in picks
    )

    # Only one usable candidate left: no random draw, so random is omitted.
    provider_health.record(tmp_path, "claude", "auth", "shared")
    sole, sole_receipt = select(
        configured, host, frozenset({"codex"}), randomize=True, randrange=lambda _n: 99
    )
    assert sole.model == "c-2" and sole_receipt is not None
    assert sole_receipt["position"] == 2 and "random" not in sole_receipt


def test_app_files_naming_a_retired_cli_are_read_without_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    claude = {"provider": "claude", "model": "opus"}
    devin = {"provider": "devin", "model": "swe"}
    files: dict[str, dict[str, Any]] = {
        "members.json": {
            "version": 1,
            "clis": {"devin": {"models": {"swe": {}}}, "codex": {"models": {}}},
            "modes": {"task": {"devin": {"models": ["swe"]}, "codex": {"models": []}}},
            "defaults": {"discussion": {"devin": "swe"}},
        },
        "permissions.json": {"version": 1, "clis": {"devin": "auto", "codex": "auto"}},
        "review.json": {
            "version": 1,
            "seats": {
                "security-reviewer": {**devin, "fallbacks": [claude]},
                "performance-reviewer": {**devin, "fallbacks": [devin | {"model": "x"}]},
            },
        },
        "review-slots.json": {
            "version": 1,
            "local": {
                "review-main": {**devin, "fallbacks": [claude]},
                "review-quick": {**devin, "fallbacks": [devin | {"model": "x"}]},
            },
            "t3": {
                "review-main": [{"instance": "claudeAgent", "model": "claude-opus-4-6"}],
            },
        },
        "orchestration.json": {
            "version": 1,
            "explorer": {"easy": devin},
            "image_generation": devin,
            "meeting": {
                "count": 2,
                "seats": [devin, {"provider": "devin", "fallbacks": [{"provider": "codex"}]}],
            },
        },
        "seats.json": {
            "version": 1,
            "seats": [
                {
                    "id": "scout",
                    "kind": "custom",
                    "role": "Scout",
                    "description": "Reads",
                    "access": "read",
                    "difficulty": "easy",
                    **devin,
                    "fast": True,
                    "fallbacks": [claude],
                },
                {
                    "id": "only-devin",
                    "kind": "custom",
                    "role": "Gone",
                    "description": "Gone",
                    "access": "read",
                    "difficulty": "easy",
                    **devin,
                },
            ],
        },
    }
    for name, document in files.items():
        (tmp_path / name).write_text(json.dumps(document))

    members = read_members()
    assert members is not None
    assert set(members.clis) == {"codex"} and set(members.modes["task"]) == {"codex"}
    assert members.defaults["discussion"] == {}
    permissions = read_permissions()
    assert permissions is not None and permissions.clis == {"codex": "auto"}
    review = _read_app_file("review.json", ReviewFile, MemberFileError)
    assert review is not None
    # The next remaining choice takes the retired primary's place; a seat with none is unbound.
    assert set(review.seats) == {"security-reviewer"}
    assert review.seats["security-reviewer"].provider == "claude"
    assert review.seats["security-reviewer"].fallbacks == []
    review_slots = _read_app_file("review-slots.json", ReviewSlotsFile, MemberFileError)
    assert review_slots is not None
    assert set(review_slots.local) == {"review-main"}
    assert review_slots.local["review-main"].provider == "claude"
    assert review_slots.local["review-main"].fallbacks == []
    assert list(review_slots.t3) == ["review-main"]
    orchestration = _read_app_file("orchestration.json", OrchestrationFile, MemberFileError)
    assert orchestration is not None
    assert "explorer" not in orchestration.model_dump()
    assert orchestration.meeting is not None
    assert orchestration.meeting.seats[0] is None
    assert orchestration.meeting.seats[1] is not None
    assert orchestration.meeting.seats[1].provider == "codex"
    assert orchestration.meeting.seats[1].fallbacks == []
    decision = _read_app_file("seats.json", SeatsFile, SeatsFileError)
    # The retired choice's speed goes with it.
    assert decision is not None and [(s.id, s.provider, s.fast) for s in decision.seats] == [
        ("scout", "claude", False)
    ]


def test_a_removed_decision_source_refuses_decision_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "decision-model.json").write_text(
        json.dumps(
            {
                "version": 1,
                "decision_provider": "ollama",
                "decision_model": "qwen3:0.6b",
                "decision_base_url": "http://127.0.0.1:11434",
            }
        )
    )
    from agentnave.decision_engine import decision_config
    from agentnave.decision_model import DecisionError

    decision = _read_app_file("decision-model.json", DecisionModelFile, MemberFileError)
    assert decision is not None and decision.decision_provider == "ollama"

    with pytest.raises(DecisionError) as refused:
        decision_config(decision)
    assert refused.value.code == "config_error" and "removed" in refused.value.message


def _t3_seat_dict(seat_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": seat_id,
        "kind": "custom",
        "role": f"Role {seat_id}",
        "description": f"Role {seat_id}",
        "access": "write",
        "difficulty": "medium",
        "candidates": [
            {
                "instance": "inst-a",
                "model": "model-a",
                "options": [{"id": "effort", "value": "high"}],
            }
        ],
        **extra,
    }


def test_t3_seats_file_strict_validation_and_activation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import t3
    from agentnave.t3_seats import (
        T3SeatsFile,
        T3SeatsFileError,
        effective_t3_seats,
        read_t3_seats,
        t3_call_state,
    )

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    codex = Host("codex", "env")

    # Missing file -> inactive.
    assert read_t3_seats() is None
    monkeypatch.setenv("T3CODE_THREAD_ID", "main-1")
    t3.reset_t3_mode_cache()
    assert effective_t3_seats(codex) is None
    assert t3_call_state(codex)[0] is None

    # Valid file with task seat, 0-candidate draft seat, image seat, and review role.
    valid: dict[str, Any] = {
        "version": 1,
        "enabled": True,
        "random_candidates": True,
        "seats": [
            _t3_seat_dict("coder"),
            _t3_seat_dict("draft", candidates=[]),
            {
                "id": "artist",
                "kind": "image",
                "role": "画图",
                "description": "生成插画",
                "access": "write",
                "candidates": [{"instance": "inst-b", "model": "img-1", "options": []}],
            },
        ],
        "review": {
            "correctness-reviewer": [{"instance": "inst-c", "model": "rev-1", "options": []}]
        },
    }
    doc = T3SeatsFile.model_validate(valid)
    assert doc.is_active()

    # Image seats are write-only, carry no difficulty (null or absent), and repeat by specialty.
    image_seats = T3SeatsFile.model_validate(
        {
            "version": 1,
            "seats": [
                {**valid["seats"][2], "difficulty": None},
                {
                    "id": "artist-photo",
                    "kind": "image",
                    "role": "写实",
                    "description": "写实照片",
                    "access": "write",
                },
            ],
        }
    )
    assert [(seat.role, seat.difficulty) for seat in image_seats.seats] == [
        ("画图", None),
        ("写实", None),
    ]

    # Active when only review has candidates; inactive when enabled=False or all 0 candidates.
    review_only = T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [_t3_seat_dict("draft", candidates=[])],
            "review": {"security-reviewer": [{"instance": "inst-c", "model": "rev-1"}]},
        }
    )
    assert review_only.is_active()
    assert not T3SeatsFile.model_validate({**valid, "enabled": False}).is_active()
    assert not T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [_t3_seat_dict("draft", candidates=[])],
            "review": {"security-reviewer": []},
        }
    ).is_active()

    # Forbidden option ids (case-insensitive) and option count / value rules.
    for forbidden in (
        "mode",
        "sandbox",
        "multitask",
        "permission",
        "permissionMode",
        "approvalPolicy",
        "runtimeMode",
        "fastMode",
        "ultracode",
        "serviceTier",
        "cyberAccessProgram",
        "SANDBOX",
        "PermissionMode",
    ):
        with pytest.raises(ValidationError, match="not allowed"):
            T3SeatsFile.model_validate(
                {
                    "version": 1,
                    "seats": [
                        _t3_seat_dict(
                            "bad-opt",
                            candidates=[
                                {
                                    "instance": "i",
                                    "model": "m",
                                    "options": [{"id": forbidden, "value": "x"}],
                                }
                            ],
                        )
                    ],
                }
            )

    invalid_docs: list[dict[str, Any]] = [
        {**valid, "extra_field": 1},  # StrictModel forbids extra keys
        {**valid, "version": 2},
        {**valid, "version": True},
        {"version": 1, "seats": [_t3_seat_dict("dup"), _t3_seat_dict("dup", role="Other")]},
        {"version": 1, "seats": [_t3_seat_dict("correctness-reviewer")]},  # review role clash
        {"version": 1, "review": {"unknown-reviewer": [{"instance": "i", "model": "m"}]}},
        {
            "version": 1,
            "seats": [
                _t3_seat_dict(
                    "too-many",
                    candidates=[{"instance": f"i{n}", "model": "m"} for n in range(5)],
                )
            ],
        },
        {
            "version": 1,
            "review": {
                "correctness-reviewer": [{"instance": f"i{n}", "model": "m"} for n in range(5)]
            },
        },
        {
            "version": 1,
            "seats": [_t3_seat_dict("ws-inst", candidates=[{"instance": " i ", "model": "m"}])],
        },
        {
            "version": 1,
            "seats": [_t3_seat_dict("ws-model", candidates=[{"instance": "i", "model": " m"}])],
        },
        {
            "version": 1,
            "seats": [
                _t3_seat_dict(
                    "two-opts",
                    candidates=[
                        {
                            "instance": "i",
                            "model": "m",
                            "options": [
                                {"id": "effort", "value": "high"},
                                {"id": "reasoningEffort", "value": "max"},
                            ],
                        }
                    ],
                )
            ],
        },
        {
            "version": 1,
            "seats": [
                _t3_seat_dict(
                    "empty-val",
                    candidates=[
                        {
                            "instance": "i",
                            "model": "m",
                            "options": [{"id": "effort", "value": "   "}],
                        }
                    ],
                )
            ],
        },
        # Reused CustomSeat metadata checks: explorer group is read-only; image has no difficulty.
        {"version": 1, "seats": [_t3_seat_dict("bad-group", kind="explorer", access="write")]},
        {
            "version": 1,
            "seats": [_t3_seat_dict("bad-img", kind="image", access="write", difficulty="easy")],
        },
    ]
    invalid_docs += [
        {"version": 1, "bosses": ["workbuddy"]},
        {"version": 1, "bosses": ["codex", "codex"]},
    ]
    for bad in invalid_docs:
        with pytest.raises(ValidationError):
            T3SeatsFile.model_validate(bad)
    assert T3SeatsFile.model_validate({"version": 1, "bosses": []}).bosses == []

    # Broken t3-seats.json raises T3SeatsFileError in T3 main thread ONLY when host mode supports T3.
    (tmp_path / "t3-seats.json").write_text("{broken json", encoding="utf-8")
    # Missing orchestration.json or off/meetings -> never touches t3-seats.json.
    assert effective_t3_seats(codex) is None
    assert t3_call_state(codex)[0] is None
    for inactive_mode in ("off", "meetings"):
        (tmp_path / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": inactive_mode}), encoding="utf-8"
        )
        assert effective_t3_seats(codex) is None
        assert t3_call_state(codex)[0] is None
    # Active T3 modes (split, parallel, decision, custom) surface broken t3-seats.json.
    for active_mode in ("split", "parallel", "decision", "custom"):
        (tmp_path / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": active_mode}), encoding="utf-8"
        )
        with pytest.raises(T3SeatsFileError, match="t3-seats.json"):
            effective_t3_seats(codex)
    # Valid t3-seats.json activates only for split/parallel/decision/custom.
    (tmp_path / "t3-seats.json").write_text(json.dumps(valid), encoding="utf-8")
    for active_mode in ("split", "parallel", "decision", "custom"):
        (tmp_path / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": active_mode}), encoding="utf-8"
        )
        assert effective_t3_seats(codex) is not None
        assert t3_call_state(codex)[0] is not None
    # effective_apps without host app_id reads as None -> inactive.
    (tmp_path / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": "split", "effective_apps": {"codex": "split"}}),
        encoding="utf-8",
    )
    assert effective_t3_seats(codex) is None
    assert effective_t3_seats(Host("codex", "env", "codex")) is not None
    # T3 child threads resolve the exact same catalog as main threads for MCP discovery parity.
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:child-1")
    t3.reset_t3_mode_cache()
    assert effective_t3_seats(Host("codex", "env", "codex")) is not None
    # Non-T3 connection stays inactive even in an active mode.
    (tmp_path / "t3-seats.json").write_text("{broken json", encoding="utf-8")
    monkeypatch.delenv("T3CODE_THREAD_ID")
    t3.reset_t3_mode_cache()
    assert effective_t3_seats(Host("codex", "env", "codex")) is None


def test_t3_bosses_select_which_hosts_run_t3_orchestration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import t3
    from agentnave.t3_seats import T3_BOSS_IDS, LegacyT3Boss, effective_t3_seats, t3_host_mode

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("T3CODE_THREAD_ID", "main-1")
    t3.reset_t3_mode_cache()
    codex = Host("codex", "env", "codex")
    seats: dict[str, Any] = {
        "version": 1,
        "enabled": True,
        "seats": [_t3_seat_dict("coder")],
    }

    def configure(preset: str, bosses: list[str] | None) -> None:
        (tmp_path / "orchestration.json").write_text(
            json.dumps({"version": 1, "preset": preset}), encoding="utf-8"
        )
        document = seats if bosses is None else {**seats, "bosses": bosses}
        (tmp_path / "t3-seats.json").write_text(json.dumps(document), encoding="utf-8")

    # No saved choice: follows the orchestration page, so only a boss that is not off.
    configure("decision", None)
    assert t3_host_mode(codex) == "split"
    assert effective_t3_seats(codex) is not None
    configure("off", None)
    assert t3_host_mode(codex) is None
    assert effective_t3_seats(codex) is None
    # A saved choice replaces that: not listed means general rules in T3, listed but off means T3 only.
    configure("custom", ["grok"])
    assert t3_host_mode(codex) is None
    assert effective_t3_seats(codex) is None
    configure("off", ["codex"])
    assert t3_host_mode(codex) == "split"
    assert effective_t3_seats(codex) is not None
    # Meetings has no T3 mode however it is selected.
    configure("meetings", ["codex"])
    assert t3_host_mode(codex) is None
    assert effective_t3_seats(codex) is None
    # A boss T3 and AgentNave do not both support is never selected.
    configure("split", None)
    assert t3_host_mode(Host("workbuddy", "env", "workbuddy")) is None
    # Unsaved choice follows the CLI: one row on selects the CLI's other, off rows too, which run
    # like split inside T3 (a row key is `<cli>`, `<cli>@<folder>` or `claude-desktop`).
    (tmp_path / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "effective_apps": {"claude": "split", "claude@a1": "off", "codex": "off"},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "t3-seats.json").write_text(json.dumps(seats), encoding="utf-8")
    account = Host("claude", "env", "claude@a1")
    assert t3_host_mode(account) == "split"
    assert effective_t3_seats(account) is not None
    assert t3_host_mode(Host("claude", "env", "claude")) == "split"
    assert t3_host_mode(Host("codex", "env", "codex")) is None
    (tmp_path / "orchestration.json").write_text(
        json.dumps({"version": 1, "effective_apps": {"claude-desktop": "split", "claude": "off"}}),
        encoding="utf-8",
    )
    assert t3_host_mode(Host("claude", "env", "claude")) == "split"
    # The tray lists and recognises the same CLIs as the server, the JS mirrors included.
    root = Path(__file__).resolve().parents[1] / "apps" / "tray"

    def strings(path: str, pattern: str) -> set[str]:
        match = re.search(pattern, (root / path).read_text("utf-8"))
        assert match is not None, (path, pattern)
        return set(re.findall(r'"([^"]+)"', match.group(1)))

    rust_bosses = r"pub const T3_BOSSES:\s*\[&str;\s*\d+\]\s*=\s*\[([^\]]*)\];"
    js_bosses = r"const T3_BOSSES\s*=\s*\[([^\]]*)\];"
    assert strings("src/rules.rs", rust_bosses) == T3_BOSS_IDS
    # The bosses a saved choice may still name are the same on both sides.
    rust_legacy = r"pub const LEGACY_T3_BOSSES:\s*\[&str;\s*\d+\]\s*=\s*\[([^\]]*)\];"
    assert strings("src/rules.rs", rust_legacy) == set(get_args(LegacyT3Boss.__value__))
    assert strings("ui/t3-seats.js", js_bosses) == T3_BOSS_IDS
    recognized = {
        boss
        for boss in T3_BOSS_IDS
        if t3.detect_t3_mode(
            Host(cast(Any, boss), "env"),
            env={"T3CODE_THREAD_ID": "main-1", "CLAUDE_CODE_ENTRYPOINT": "t3-code"},
            parent_pid=1,
        )
        == "main"
    }
    # Only the CLIs AgentNave recognises inside T3 can have T3 orchestration switched on.
    assert recognized == T3_BOSS_IDS

    # T3 seat-pick records capture reasoning effort across effort, thinking, and thought_level IDs.
    from agentnave import t3_seat_picks
    from agentnave.t3_cache import InstanceModels
    from agentnave.t3_seats import T3Candidate, T3Option

    for option_id, expected in (
        ("reasoningEffort", "high"),
        ("thinking", "xhigh"),
        ("thought_level", "medium"),
    ):
        cand = T3Candidate(
            instance="pi",
            model="google-ai-ultra/gemini-4-hydrogen",
            options=[T3Option(id=option_id, value=expected)],
        )
        recorded = t3_seat_picks.seats(
            [("worker-medium", "通用执行", "worker", [cand], [])],
            "worker-medium",
            [cand],
            None,
            lambda _c: InstanceModels(driver="pi", slugs=frozenset()),
        )
        assert recorded[0]["candidates"][0]["effort"] == expected


def test_t3_cache_filtering_unknown_passthrough_path_safety_and_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from agentnave.t3_cache import InstanceAvailability, probe_for

    home = tmp_path / "t3-home"
    caches = home / "caches"
    caches.mkdir(parents=True)
    monkeypatch.setenv("T3CODE_HOME", str(home))
    now = datetime(2026, 11, 24, 10, 0, 0, tzinfo=UTC)

    def check_instance(instance: str, model: str, *, now: datetime = now) -> InstanceAvailability:
        return probe_for(now=now)(instance, model)

    def write(name: str, payload: object) -> None:
        (caches / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")

    # Missing, corrupt JSON, non-object, wrong types -> unknown (not excluded).
    assert check_instance("missing", "m", now=now).available is True
    (caches / "corrupt.json").write_text("{not-json", encoding="utf-8")
    assert check_instance("corrupt", "m", now=now).available is True
    write("array", [1, 2, 3])
    assert check_instance("array", "m", now=now).available is True
    write(
        "wrong-types",
        {
            "driver": "claudeAgent",
            "enabled": "false",
            "installed": 0,
            "status": 123,
            "auth": {"status": 0, "email": "hidden@example.com"},
            "usageLimits": {
                "windows": [
                    {"id": "five_hour", "usedPercent": True, "resetsAt": "2026-11-24T12:00:00Z"},
                    {"id": "seven_day", "usedPercent": "100"},
                    "nope",
                    {"usedPercent": 100},
                ]
            },
        },
    )
    assert check_instance("wrong-types", "m", now=now).available is True

    # Path traversal and symlink outside caches/ -> treated as unknown, never read.
    outside = tmp_path / "escape.json"
    outside.write_text(json.dumps({"enabled": False}), encoding="utf-8")
    for bad_name in ("../escape", "a/b", "a\\b", "..", ".", "bad\x00name"):
        assert check_instance(bad_name, "m", now=now).available is True
    link = caches / "sym.json"
    link.symlink_to(outside)
    assert check_instance("sym", "m", now=now).available is True

    # Explicit exclusions (and auth.email never leaks).
    write("disabled", {"enabled": False})
    assert not check_instance("disabled", "m", now=now).available
    write("uninstalled", {"enabled": True, "installed": False})
    assert not check_instance("uninstalled", "m", now=now).available
    write("errored", {"enabled": True, "installed": True, "status": "error"})
    assert not check_instance("errored", "m", now=now).available
    write("status-disabled", {"status": "disabled"})
    assert not check_instance("status-disabled", "m", now=now).available
    write(
        "unauth",
        {
            "driver": "claudeAgent",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "auth": {"status": "unauthenticated", "email": "private-user@example.com"},
        },
    )
    unauth = check_instance("unauth", "m", now=now)
    assert not unauth.available
    assert "private-user@example.com" not in (unauth.reason or "")

    # Quota rules: claudeAgent checks five_hour/seven_day; codex checks primary/secondary.
    write(
        "claude-full",
        {
            "driver": "claudeAgent",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "auth": {"status": "authenticated", "email": "secret@example.com"},
            "usageLimits": {
                "windows": [
                    {"id": "five_hour", "usedPercent": 100, "resetsAt": "2026-11-24T12:00:00Z"},
                    {"id": "seven_day", "usedPercent": 105, "resetsAt": "2026-11-26T00:00:00Z"},
                ]
            },
        },
    )
    claude_full = check_instance("claude-full", "m", now=now)
    assert not claude_full.available
    assert claude_full.resets_at == datetime(2026, 11, 26, 0, 0, 0, tzinfo=UTC)
    assert "secret@example.com" not in (claude_full.reason or "")

    # Past reset or usedPercent < 100 -> not excluded.
    write(
        "claude-expired",
        {
            "driver": "claudeAgent",
            "usageLimits": {
                "windows": [
                    {"id": "five_hour", "usedPercent": 100, "resetsAt": "2026-11-24T09:59:59Z"},
                    {"id": "seven_day", "usedPercent": 99.9, "resetsAt": "2026-11-26T00:00:00Z"},
                ]
            },
        },
    )
    assert check_instance("claude-expired", "m", now=now).available is True

    write(
        "codex-full",
        {
            "driver": "codex",
            "usageLimits": {
                "windows": [
                    {"id": "primary", "usedPercent": 100, "resetsAt": "2026-11-24T11:30:00Z"},
                ]
            },
        },
    )
    codex_full = check_instance("codex-full", "m", now=now)
    assert not codex_full.available
    assert codex_full.resets_at == datetime(2026, 11, 24, 11, 30, 0, tzinfo=UTC)


def test_t3_cache_excludes_disabled_removed_and_stale_instances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from agentnave.t3_cache import probe_for

    home = tmp_path / "t3-home"
    caches = home / "caches"
    userdata = home / "userdata"
    caches.mkdir(parents=True)
    userdata.mkdir(parents=True)
    monkeypatch.setenv("T3CODE_HOME", str(home))
    now = datetime(2026, 12, 5, 14, 25, 0, tzinfo=UTC)

    def write(name: str, payload: object) -> None:
        (caches / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")

    write(
        "acpRegistry_grok",
        {
            "instanceId": "acpRegistry_grok",
            "driver": "acpRegistry",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "checkedAt": "2026-12-05T14:20:00Z",
        },
    )
    write(
        "acpRegistry_removed",
        {
            "instanceId": "acpRegistry_removed",
            "driver": "acpRegistry",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "checkedAt": "2026-12-05T14:19:00Z",
        },
    )
    write(
        "codex",
        {
            "instanceId": "codex",
            "driver": "codex",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "checkedAt": "2026-12-05T14:18:00Z",
        },
    )
    write(
        "cursor",
        {
            "instanceId": "cursor",
            "driver": "cursor",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "checkedAt": "2026-12-05T14:18:00Z",
        },
    )
    write(
        "grok",
        {
            "instanceId": "grok",
            "driver": "grok",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "checkedAt": "2026-12-04T14:31:32Z",
        },
    )
    write(
        "aged_builtin",
        {
            "instanceId": "aged_builtin",
            "driver": "aged_builtin",
            "enabled": True,
            "installed": True,
            "status": "ready",
            "checkedAt": "2026-12-03T10:00:00Z",
        },
    )
    (userdata / "settings.json").write_text(
        json.dumps(
            {
                "providerInstances": {
                    "acpRegistry_grok": {"driver": "acpRegistry", "enabled": True},
                    "cursor": {"driver": "cursor", "enabled": False},
                    "disabled_without_cache": {"driver": "pi", "enabled": False},
                }
            }
        ),
        encoding="utf-8",
    )
    (userdata / "server-runtime.json").write_text(
        json.dumps({"startedAt": "2026-12-04T15:29:21Z"}),
        encoding="utf-8",
    )

    probe = probe_for(now=now)
    assert probe("acpRegistry_grok", "grok-4.7").available is True
    # Built-in singleton absent from providerInstances stays available while freshly checked.
    assert probe("codex", "gpt-6.2-sol").available is True
    # Explicitly disabled in settings.json -> excluded even with enabled cache or absent cache.
    assert probe("cursor", "c").available is False
    assert probe("disabled_without_cache", "m").available is False
    # Custom/ACP instance missing from providerInstances -> excluded immediately.
    assert probe("acpRegistry_removed", "m").available is False
    # Retired built-in instance older than server-runtime startedAt -> excluded.
    assert probe("grok", "grok-4.7").available is False
    # Fallback > 24h staleness still excludes even when server-runtime.json is removed.
    (userdata / "server-runtime.json").unlink()
    assert probe_for(now=now)("aged_builtin", "m").available is False
    # Within 24h and without server-runtime.json, grok stays available until > 24h.
    assert probe_for(now=now)("grok", "grok-4.7").available is True
    # A long-running T3 checked aged_builtin after it started and stopped polling it -> current.
    (userdata / "server-runtime.json").write_text(
        json.dumps({"startedAt": "2026-12-03T09:00:00Z"}),
        encoding="utf-8",
    )
    assert probe_for(now=now)("aged_builtin", "m").available is True


@pytest.mark.parametrize(
    ("driver", "windows", "stopped", "free"),
    [
        # A scoped Claude week stops its own model; overage spend stops none.
        ("claudeAgent", ["seven_day_opus"], ["claude-opus-5-5"], ["claude-sonnet-5-5"]),
        ("claudeAgent", ["monthly_spend"], [], ["claude-opus-5-5"]),
        # The Codex credit cap only matters without plan windows.
        ("codex", ["individual"], ["gpt-6-luna"], []),
        ("codex", ["individual", "-primary"], [], ["gpt-6-luna"]),
        ("grok", ["subscription"], ["grok-4.6"], []),
        (
            "antigravity",
            ["gemini-weekly"],
            ["gemini-4-neon"],
            ["claude-opus-5-5", "gemini-4-argon"],
        ),
        ("antigravity", ["gemini-argon-5h"], ["gemini-4-argon"], ["gemini-4-neon"]),
        ("antigravity", ["3p-weekly"], ["claude-opus-5-5"], ["gemini-4-neon"]),
        ("cursor", ["apiPercentUsed"], ["gpt-6-luna"], ["auto"]),
        ("cursor", ["apiPercentUsed", "autoPercentUsed"], ["auto"], []),
        ("opencode", ["go_weekly"], ["opencode-go/x"], ["openai/y"]),
        ("muse", ["weekly"], ["anything"], []),
        ("opencode", ["scoped@a/b"], ["a/b"], ["a/c"]),
    ],
)
def test_t3_quota_stops_only_the_models_each_full_window_covers(
    driver: str, windows: list[str], stopped: list[str], free: list[str]
) -> None:
    from datetime import UTC, datetime

    from agentnave.t3_quota import exhausted_windows

    limits = {
        "windows": [
            {
                "id": name.removeprefix("-").split("@")[0],
                # A leading "-" is a window with room left; "@" scopes it to one model.
                "usedPercent": 10 if name.startswith("-") else 100,
                **({"modelIds": [name.split("@")[1]]} if "@" in name else {}),
            }
            for name in windows
        ]
    }
    now = datetime(2026, 11, 24, 10, tzinfo=UTC)
    assert all(exhausted_windows(driver, limits, model, now) for model in stopped)
    assert not any(exhausted_windows(driver, limits, model, now) for model in free)


def test_a_decision_model_left_in_the_old_file_is_not_replaced_by_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    assert read_decision_model() is None
    old = tmp_path / "decision-seats.json"
    # An old file without a decision model leaves the new user's default in place.
    old.write_text(json.dumps({"version": 1, "seats": []}))
    assert read_decision_model() is None
    # A source this version could not carry over is not silently swapped for the default.
    for content in (json.dumps({"version": 1, "decision_provider": "ollama"}), "{broken"):
        old.write_text(content)
        with pytest.raises(DecisionModelFileError, match="decision-seats.json"):
            read_decision_model()
    (tmp_path / "decision-model.json").write_text(json.dumps({"version": 1}))
    document = read_decision_model()
    assert document is not None and document.decision_provider == "gemini"


def test_decision_model_multi_provider_defaults_and_validation() -> None:
    # A document naming no source defaults to gemini / gemini-decision-2 / None.
    legacy = DecisionModelFile.model_validate({"version": 1})
    assert legacy.decision_provider == "gemini"
    assert legacy.decision_model == "gemini-decision-2"
    assert legacy.decision_base_url is None

    # Fixed providers accept omitted or exact model (trimmed) and reject non-empty base URLs.
    openai = DecisionModelFile.model_validate({"version": 1, "decision_provider": "openai"})
    assert openai.decision_model == "gpt-6-luna" and openai.decision_base_url is None
    gemini_empty_url = DecisionModelFile.model_validate(
        {"version": 1, "decision_model": "  gemini-decision-1 ", "decision_base_url": ""}
    )
    assert gemini_empty_url.decision_model == "gemini-decision-1"
    assert gemini_empty_url.decision_base_url is None
    # Gemini takes any model id, so a newer Decisions model needs no release.
    gemini_other = DecisionModelFile.model_validate(
        {"version": 1, "decision_model": "gemini-decision-3"}
    )
    assert gemini_other.decision_model == "gemini-decision-3"

    # TypeSafe and OpenRouter provide defaults and allow visible ASCII model IDs up to 200 chars.
    ts = DecisionModelFile.model_validate({"version": 1, "decision_provider": "typesafe"})
    assert ts.decision_model == "jev-1.16.0"
    or_doc = DecisionModelFile.model_validate({"version": 1, "decision_provider": "openrouter"})
    assert or_doc.decision_model == "liquid/d1.3-ultra"
    custom_id = "m" * 200
    assert (
        DecisionModelFile.model_validate(
            {"version": 1, "decision_provider": "openrouter", "decision_model": f" {custom_id} "}
        ).decision_model
        == custom_id
    )

    # A custom address is trimmed of trailing slashes.
    assert (
        DecisionModelFile.model_validate(
            {
                "version": 1,
                "decision_provider": "custom",
                "decision_model": "m",
                "decision_base_url": "http://LOCALHOST:9000///",
            }
        ).decision_base_url
        == "http://LOCALHOST:9000"
    )
    assert (
        DecisionModelFile.model_validate(
            {
                "version": 1,
                "decision_provider": "custom",
                "decision_model": "custom-1",
                "decision_base_url": "https://decision.example.com/api/",
            }
        ).decision_base_url
        == "https://decision.example.com/api"
    )

    # Invalid provider/model/base_url combinations are rejected.
    invalid_cases: list[dict[str, Any]] = [
        {"decision_provider": "unknown"},
        {"decision_provider": "Gemini"},
        {"decision_provider": "OpenAI"},
        {"decision_provider": " openrouter"},
        {"decision_provider": "perplexity_local"},
        {"decision_provider": "gemini", "decision_model": "bad model"},
        {"decision_provider": "gemini", "decision_model": ""},
        {"decision_provider": "gemini", "decision_model": None},
        {"decision_provider": "openai", "decision_model": "gpt-5"},
        {"decision_provider": "gemini", "decision_base_url": "https://example.com"},
        {"decision_provider": "openai", "decision_base_url": "https://api.openai.com"},
        {"decision_provider": "typesafe", "decision_base_url": "https://api.typesafe.ai"},
        {"decision_provider": "openrouter", "decision_base_url": "https://openrouter.ai"},
        {"decision_provider": "typesafe", "decision_model": ""},
        {"decision_provider": "typesafe", "decision_model": "bad model"},
        {"decision_provider": "openrouter", "decision_model": "模型"},
        {"decision_provider": "openrouter", "decision_model": "x" * 201},
        {"decision_provider": "custom", "decision_base_url": "https://example.com"},
        {"decision_provider": "custom", "decision_model": "m"},
        {"decision_provider": "custom", "decision_model": "m", "decision_base_url": ""},
    ]
    for case in invalid_cases:
        with pytest.raises(ValidationError):
            DecisionModelFile.model_validate({"version": 1, **case})


@pytest.mark.parametrize(
    ("url", "accepted"),
    [
        ("https://example.com/v1", True),
        ("http://localhost:11434", True),
        ("http://127.0.0.1:11434/v1/", True),
        ("http://127.0.0.2:8080", True),
        ("http://[::1]:11434", True),
        ("https://example.com/" + "a" * 492, True),
        ("https://example.com/" + "a" * 493, False),
        ("http://192.168.1.2:11434", False),
        ("http://example.com", False),
        ("ftp://127.0.0.1:11434", False),
        ("https://user:pass@example.com", False),
        ("https://@example.com", False),
        ("https://evil.com\\@127.0.0.1", False),
        ("https://example.com/v1?x=1", False),
        ("https://example.com/v1?", False),
        ("https://example.com/v1#frag", False),
        ("https://example.com/v1#", False),
        ("https://example.com:99999", False),
        ("https://example.com:", False),
        ("https://example.com/with space", False),
    ],
)
def test_decision_base_url_security_boundaries(url: str, accepted: bool) -> None:
    payload = {
        "version": 1,
        "decision_provider": "custom",
        "decision_model": "decider",
        "decision_base_url": url,
    }
    if accepted:
        assert DecisionModelFile.model_validate(payload).decision_base_url == url.rstrip("/")
    else:
        with pytest.raises(ValidationError):
            DecisionModelFile.model_validate(payload)


def test_review_replacements_image_seat_and_listings_distinguish_claude_accounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave import account_limits, provider_health

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    a1_dir, a2_dir = tmp_path / "claude-a1", tmp_path / "claude-a2"
    (tmp_path / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "a1",
                        "provider": "claude",
                        "label": "工作",
                        "dir": str(a1_dir),
                        "managed": True,
                    },
                    {
                        "id": "a2",
                        "provider": "claude",
                        "label": "个人",
                        "dir": str(a2_dir),
                        "managed": False,
                    },
                ],
            }
        )
    )
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {"models": {"opus": {}}},
                    "codex": {"models": {"gpt": {}}},
                },
                "modes": {
                    "task": {
                        "claude": {"models": ["opus"], "default": "opus"},
                        "codex": {"models": ["gpt"], "default": "gpt"},
                    },
                    "discussion": {
                        "claude": {"models": ["opus"], "default": "opus"},
                        "codex": {"models": ["gpt"], "default": "gpt"},
                    },
                },
            }
        )
    )
    (tmp_path / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {
                    "correctness-reviewer": {"provider": "claude", "model": "opus"},
                    "security-reviewer": {"provider": "codex", "model": "gpt"},
                },
            }
        )
    )
    (tmp_path / "settings.json").write_text(
        json.dumps({"version": 1, "account_concurrency": {"claude": 1}})
    )

    # Default Claude host excludes its own default account, but lists a1/a2 as full-mode members
    # and offers a1 as a same-model replacement when the host's own account is skipped/excluded.
    host = Host("claude", "env")
    write_group_seats(
        tmp_path / "orchestration.json",
        {
            "version": 1,
            "preset": "off",
            "host_cli": {"claude": "skip"},
            "image_generation": {"provider": "claude", "account": "a1", "model": "opus"},
        },
    )
    listed = list_members(frozenset({"claude"}), host)
    claude_members = {m.account: m.modes for m in listed.members if m.provider == "claude"}
    assert claude_members == {None: ["discussion"], "a1": None, "a2": None}
    assert all(a.available is None and a.reason is None for a in listed.accounts)

    correctness = listed.review["review-main"]
    assert correctness.available is False
    assert correctness.replacement is not None
    assert correctness.replacement.provider == "claude"
    assert correctness.replacement.account == "a1"
    assert correctness.replacement.provider_options == {"model": "opus"}

    # Filling a1's concurrency slot and auth-failing a2 reflects in accounts listing and skips them.
    claim = account_limits.acquire_slot("claude", "a1")
    try:
        provider_health.record(tmp_path, "claude", "auth", None, account="a2")
        listed_busy = list_members(frozenset({"claude"}), host)
        by_id = {a.id: a for a in listed_busy.accounts}
        assert by_id["a1"].available is False and "concurrency limit" in (by_id["a1"].reason or "")
        assert by_id["a2"].available is False and "auth" in (by_id["a2"].reason or "")
        # Both a1 (full) and a2 (auth) are unavailable, so replacement falls back to codex.
        rep = listed_busy.review["review-main"].replacement
        assert rep is not None and rep.provider == "codex" and rep.account is None
    finally:
        claim.release()

    # Model-only cooldown on a1 keeps available=None but surfaces reason in accounts listing.
    provider_health.clear(tmp_path, "claude", account="a2")
    provider_health.record(
        tmp_path, "claude", "quota", "opus", datetime.now(UTC) + timedelta(hours=1), account="a1"
    )
    by_id = {a.id: a for a in list_members(frozenset({"claude"}), host).accounts}
    assert by_id["a1"].available is None and "quota" in (by_id["a1"].reason or "")
    assert by_id["a2"].available is None and by_id["a2"].reason is None

    # Image seat visibility checks is_host_account per choice.
    image = _image_seat("image-generator", "claude", "生图")
    orch_a1 = SeatsFile.model_validate({"version": 1, "seats": [image | {"account": "a1"}]})
    orch_default = SeatsFile.model_validate({"version": 1, "seats": [image]})
    assert orch_a1.visible(host).get("image-generator") is not None
    assert orch_default.visible(host).get("image-generator") is None
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(a1_dir))
    assert orch_a1.visible(host).get("image-generator") is None
    assert orch_default.visible(host).get("image-generator") is None
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(a2_dir))
    assert orch_a1.visible(host).get("image-generator") is not None


def test_only_recommendation_payload_includes_provider_and_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.mcp_recommend import recommendation_payload
    from agentnave.orchestration_roles import CustomSeatStatus
    from agentnave.seat_recommendation import Candidate, Recommendation, describe

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "a1",
                        "provider": "claude",
                        "label": "工作",
                        "dir": str(tmp_path / "claude-a1"),
                        "managed": True,
                    }
                ],
            }
        )
    )
    seat = CustomSeatStatus(
        id="s-1",
        provider="claude",
        model="opus",
        account="a1",
        kind="custom",
        role="后端",
        description="后端",
        access="write",
        difficulty="hard",
    )
    described = describe(seat)
    assert described == "后端"

    rec = Recommendation(
        seat="backend-hard",
        role="后端",
        confidence=0.9,
        native=False,
        decision_model_called=True,
        candidates=[
            Candidate("backend-hard", "后端", 0.9, False, "hard", "claude", "a1"),
            Candidate("other", "其他", 0.1, False, "easy", "codex", None),
        ],
        difficulty="hard",
        provider="claude",
        account="a1",
    )
    payload = recommendation_payload(rec)
    assert payload.get("provider") == "claude"
    assert payload.get("account") == "a1"
    candidates = payload.get("candidates")
    assert candidates is not None
    assert candidates[0].get("provider") == "claude"
    assert candidates[0].get("account") == "a1"
    assert candidates[1].get("provider") == "codex"
    assert "account" not in candidates[1]
    # A non-running receipt (e.g., native_seat/not_started) still moves the chosen candidate.
    moved = recommendation_payload(rec, cast(Any, {"provider": "codex", "reason": "started"}))
    assert moved.get("provider") == "codex" and "account" not in moved
    moved_candidates = moved.get("candidates")
    assert moved_candidates is not None
    assert moved_candidates[0].get("provider") == "codex"
    assert "account" not in moved_candidates[0]
    # A running start_agent receipt keeps the hit summary and omits candidates / top-level duplicates.
    running = recommendation_payload(
        rec, cast(Any, {"status": "running", "provider": "codex", "reason": "started"})
    )
    assert running == {
        "role": "后端",
        "seat": "backend-hard",
        "difficulty": "hard",
        "confidence": 0.9,
        "decision_model_called": True,
    }
    # Confidence is rounded to 2 decimal places on running receipts.
    rec_precise = Recommendation(
        seat="backend-hard",
        role="后端",
        confidence=0.8333333333333334,
        decision_model_called=True,
        native=False,
        candidates=rec.candidates,
        difficulty="hard",
        provider="claude",
    )
    running_precise = recommendation_payload(
        rec_precise, cast(Any, {"status": "running", "provider": "claude", "reason": "started"})
    )
    assert running_precise.get("confidence") == 0.83
    assert "candidates" not in running_precise and "provider" not in running_precise
    # Compact seat_fallback shortens freeze/cooldown tutorials while keeping ADR-0107 note.
    from agentnave.seat_fallbacks import (
        ORDERED_FALLBACK_NOTE,
        SeatFallback,
        SkippedChoice,
        compact_seat_fallback,
    )

    raw_fb = SeatFallback(
        position=2,
        skipped=[
            SkippedChoice(
                provider="codex",
                model="gpt-5.4",
                reason=(
                    "codex CLI (all accounts) is frozen by the user until 2026-12-27T00:00:00Z "
                    "and resumes automatically then; this is not a quota or sign-in failure. "
                    "See list_members for a replacement. The user can lift it earlier in App, "
                    "or ask you to call clear_provider_cooldown(provider='codex')."
                ),
            ),
            SkippedChoice(
                provider="grok",
                model="grok-4",
                reason=(
                    "grok CLI model grok-4 recently reported quota; cooling down until "
                    "2026-12-27T01:00:00.123456Z. See list_members for a replacement. The user can "
                    "clear it in App, or ask you to call clear_provider_cooldown."
                ),
            ),
        ],
        note=ORDERED_FALLBACK_NOTE,
    )
    compacted_fb = compact_seat_fallback(raw_fb)
    assert compacted_fb["position"] == 2
    assert compacted_fb["note"] == ORDERED_FALLBACK_NOTE
    assert compacted_fb["skipped"][0]["reason"] == "frozen until 2026-12-27T00:00:00Z"
    assert (
        compacted_fb["skipped"][1]["reason"] == "quota cooldown until 2026-12-27T01:00:00.123456Z"
    )
    # Original object is untouched.
    assert "clear_provider_cooldown" in raw_fb["skipped"][0]["reason"]


def test_replacements_skip_the_same_login_and_the_hosts_account_for_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.members import (
        _is_usable_replacement,  # pyright: ignore[reportPrivateUsage]
    )
    from agentnave.orchestration_roles import ReviewSeat

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    default_dir = tmp_path / "claude-default"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(default_dir))
    (tmp_path / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "a1",
                        "provider": "claude",
                        "label": "同目录",
                        "dir": str(default_dir),
                        "managed": False,
                    },
                    {
                        "id": "a2",
                        "provider": "claude",
                        "label": "另一个",
                        "dir": str(tmp_path / "a2"),
                        "managed": False,
                    },
                ],
            }
        )
    )

    def usable(host: Host, seat: ReviewSeat, provider: str, account: str | None, **kw: Any) -> bool:
        return _is_usable_replacement(
            seat,
            cast(Any, provider),
            account,
            "opus",
            host=host,
            excluded=frozenset(),
            unhealthy={},
            full={},
            **kw,
        )

    codex_host = Host("codex", "env")
    default_seat = ReviewSeat(provider="claude", model="opus")
    # a1 keeps the default account's login, so it cannot stand in for it; a2 can.
    assert not usable(codex_host, default_seat, "claude", "a1")
    assert usable(codex_host, default_seat, "claude", "a2")

    claude_host = Host("claude", "env")
    codex_seat = ReviewSeat(provider="codex", model="opus")
    # An image seat never falls back to the host's own account; a task seat may.
    assert not usable(claude_host, codex_seat, "claude", None, image=True)
    assert usable(claude_host, codex_seat, "claude", None)
    assert usable(claude_host, codex_seat, "claude", "a2", image=True)


def test_meeting_seat_fallbacks_validation_and_list_members_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import ValidationError

    from agentnave import provider_health
    from agentnave.members import read_members

    def _which(cmd: str) -> str:
        return f"/usr/bin/{cmd}"

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("agentnave.adapters.base.shutil.which", _which)
    (tmp_path / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "工作",
                        "dir": str(tmp_path / "claude-work"),
                        "managed": False,
                    }
                ],
            }
        )
    )
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {"models": {"opus": {"efforts": ["high"]}}},
                    "codex": {"models": {"gpt-6": {}}},
                    "grok": {"models": {"grok-3": {}}},
                },
                "modes": {
                    "discussion": {
                        "claude": {"models": ["opus"], "default": "opus"},
                        "codex": {"models": ["gpt-6"], "default": "gpt-6"},
                    }
                },
            }
        )
    )
    (tmp_path / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "meetings",
                "meeting": {
                    "count": 3,
                    "seats": [
                        {
                            "provider": "claude",
                            "account": "work",
                            "model": "legacy-ignored",
                            "effort": "low",
                            "fallbacks": [{"provider": "codex"}, {"provider": "grok"}],
                        },
                        {"provider": "claude", "account": "work"},
                        None,
                    ],
                },
            }
        )
    )

    with pytest.raises(ValidationError):
        OrchestrationFile.model_validate(
            {
                "version": 1,
                "preset": "meetings",
                "meeting": {
                    "count": 2,
                    "seats": [
                        {
                            "provider": "claude",
                            "account": "work",
                            "fallbacks": [{"provider": "claude", "account": "work"}],
                        }
                    ],
                },
            }
        )
    with pytest.raises(ValidationError):
        OrchestrationFile.model_validate(
            {
                "version": 1,
                "preset": "meetings",
                "meeting": {
                    "count": 2,
                    "seats": [
                        {
                            "provider": "codex",
                            "fallbacks": [
                                {"provider": "claude"},
                                {"provider": "grok"},
                                {"provider": "pi"},
                                {"provider": "zcode"},
                            ],
                        }
                    ],
                },
            }
        )

    assert read_members() is not None
    # Active cooldown on claude@work promotes first usable fallback (codex) in meeting status,
    # while seat[1] (no fallbacks) shows available=False.
    provider_health.record(tmp_path, "claude", "quota", account="work")
    listed = list_members(frozenset(), Host("codex", "env"))
    assert listed.meeting is not None
    assert listed.meeting.count == 3
    seat0, seat1, seat2 = listed.meeting.seats
    assert seat0 is not None
    assert seat0.provider == "codex" and seat0.model == "gpt-6"
    assert seat0.fallback_position == 1 and seat0.available is None
    assert [(fb.provider, fb.available, fb.model) for fb in seat0.fallbacks] == [
        ("codex", True, "gpt-6"),
        ("grok", False, None),
    ]
    assert seat0.fallbacks[1].reason is not None
    assert seat1 is not None
    assert seat1.provider == "claude" and seat1.account == "work" and seat1.available is False
    assert seat2 is None

    # Mode "off" omits meeting status even when orchestration.json retains meeting config;
    # legacy non-string model/effort on a primary seat remain ignored matching Rust.
    assert (
        OrchestrationFile.model_validate(
            {
                "version": 1,
                "preset": "off",
                "meeting": {"count": 2, "seats": [{"provider": "codex", "model": 1, "effort": 5}]},
            }
        ).meeting
        is not None
    )
    (tmp_path / "orchestration.json").write_text(
        json.dumps(
            {
                "version": 1,
                "preset": "off",
                "meeting": {"count": 2, "seats": [{"provider": "codex"}]},
            }
        )
    )
    assert list_members(frozenset(), Host("codex", "env")).meeting is None


def test_member_summary_stays_small_keeps_account_modes_and_expands_one_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.member_summary import project_members
    from agentnave.t3_mcp import _discussion_only_members  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    (tmp_path / "accounts.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "id": "work",
                        "provider": "claude",
                        "label": "工作",
                        "dir": str(tmp_path / "claude-work"),
                        "managed": True,
                    }
                ],
            }
        )
    )
    claude = [f"claude-model-{index}" for index in range(13)]
    antigravity = [f"agy-model-{index}" for index in range(20)]
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {"models": {name: {"efforts": ["low", "high"]} for name in claude}},
                    "antigravity": {"models": {name: {} for name in antigravity}},
                },
                "modes": {
                    mode: {
                        "claude": {"models": claude, "default": claude[0]},
                        "antigravity": {"models": antigravity, "default": antigravity[0]},
                    }
                    for mode in ("task", "discussion")
                },
            }
        )
    )

    def size(rows: list[Any]) -> int:
        return len(json.dumps([row.model_dump(mode="json") for row in rows]))

    # The host's own claude account is excluded from tasks while the work account is not.
    listed = list_members(frozenset({"claude"}), Host("claude"))
    assert len(listed.members) == 13 * 2 + 20
    summary = project_members(listed.members)
    assert [(row.provider, row.modes, row.accounts) for row in summary] == [
        ("claude", ["discussion"], ["default"]),
        ("claude", None, ["work"]),
        ("antigravity", None, ["default"]),
    ]
    first = summary[0].model_dump(mode="json")
    assert first["model_count"] == 13 and "any_model" not in first
    assert first["defaults"] == {"discussion": {"model": claude[0]}}
    assert summary[1].model_dump(mode="json")["defaults"].keys() == {"task", "discussion"}
    assert size(summary) < 800 < size(listed.members) / 5
    t3_summary = project_members(_discussion_only_members(listed.members))
    assert [(row.provider, row.modes, row.accounts) for row in t3_summary] == [
        ("claude", ["discussion"], ["default", "work"]),
        ("antigravity", ["discussion"], ["default"]),
    ]
    assert size(t3_summary) < 600

    # Expanding a CLI lists its model rows, merged where only the account differs.
    same_modes = list_members(frozenset(), Host("codex"))
    expanded = project_members(same_modes.members, "claude")
    claude_rows = [row.model_dump(mode="json") for row in expanded if row.provider == "claude"]
    assert [row["model"] for row in claude_rows] == claude
    assert all(row["accounts"] == ["default", "work"] for row in claude_rows)
    assert claude_rows[0]["default"] is True and claude_rows[1]["default"] is None
    assert [row.provider for row in expanded[13:]] == ["antigravity"]


def test_review_slots_catalog_derivation_precedence_and_reserved_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import t3
    from agentnave.review_slots import (
        LEGACY_REVIEW_ROLES,
        REVIEW_SLOTS,
        read_review_slots,
        resolve_local_slots,
        resolve_t3_slots,
        review_seats_catalog,
    )
    from agentnave.seats import read_seats
    from agentnave.t3_seats import T3SeatsFileError, effective_t3_seats

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)

    catalog = review_seats_catalog()
    assert [slot.id for slot in catalog.slots] == list(REVIEW_SLOTS)
    assert set(catalog.legacy_roles) == LEGACY_REVIEW_ROLES
    assert catalog.legacy_verify_priority == (
        "adversarial-verifier",
        "security-reviewer",
        "architecture-reviewer",
    )

    # Missing review-slots.json and review.json -> all 3 slots unconfigured.
    empty_local = resolve_local_slots()
    assert all(
        empty_local[s].seat is None and empty_local[s].source == "not_configured"
        for s in REVIEW_SLOTS
    )

    # Read-only derivation from review.json respects legacy_verify_priority and ignores non-derived roles.
    (tmp_path / "review.json").write_text(
        json.dumps(
            {
                "version": 1,
                "seats": {
                    "correctness-reviewer": {"provider": "codex", "model": "m-main"},
                    "architecture-reviewer": {"provider": "claude", "model": "m-arch"},
                    "security-reviewer": {"provider": "claude", "model": "m-sec"},
                    "adversarial-verifier": {"provider": "claude", "model": "m-adv"},
                    "performance-reviewer": {"provider": "pi", "model": "m-perf"},
                },
            }
        )
    )
    derived = resolve_local_slots()
    assert derived["review-main"].seat is not None
    assert derived["review-main"].seat.model == "m-main"
    assert derived["review-main"].source == "review.json"
    assert derived["review-main"].derived_from == "correctness-reviewer"
    # review-quick is absent in review.json, so it explicitly inherits review-main.
    assert derived["review-quick"].seat is not None
    assert derived["review-quick"].seat.model == "m-main"
    assert derived["review-quick"].inherited_from == "review-main"
    # adversarial-verifier beats security-reviewer and architecture-reviewer.
    assert derived["review-verify"].seat is not None
    assert derived["review-verify"].seat.model == "m-adv"
    assert derived["review-verify"].derived_from == "adversarial-verifier"
    assert derived["review-verify"].inherited_from is None

    # When review-slots.json exists, it is the sole truth (never falls back to review.json).
    (tmp_path / "review-slots.json").write_text(json.dumps({"version": 1, "local": {}, "t3": {}}))
    sole = resolve_local_slots()
    assert all(sole[s].seat is None and sole[s].source == "not_configured" for s in REVIEW_SLOTS)

    # Broken review-slots.json raises MemberFileError (never falls back) and sets review_error.
    (tmp_path / "review-slots.json").write_text("{broken")
    with pytest.raises(MemberFileError, match="review-slots.json"):
        read_review_slots()
    with pytest.raises(MemberFileError, match="review-slots.json"):
        resolve_local_slots()
    listed = list_members(frozenset(), Host("codex", "env"))
    assert listed.review == {} and "review-slots.json" in (listed.review_error or "")

    # T3 activation counts review-slots.json.t3 even when t3-seats.json has no seats or legacy review.
    monkeypatch.setenv("T3CODE_THREAD_ID", "main-1")
    t3.reset_t3_mode_cache()
    codex = Host("codex", "env", "codex")
    (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "split"}))
    (tmp_path / "t3-seats.json").write_text(
        json.dumps({"version": 1, "enabled": True, "seats": [], "review": {}})
    )
    # Still broken review-slots.json with empty task seats -> T3 surfaces T3SeatsFileError.
    with pytest.raises(T3SeatsFileError, match="review-slots.json"):
        effective_t3_seats(codex)
    # Corrupt review-slots.json must NOT disable valid T3 task seats.
    (tmp_path / "t3-seats.json").write_text(
        json.dumps({"version": 1, "enabled": True, "seats": [_t3_seat_dict("s-1")], "review": {}})
    )
    active_with_corrupt_review = effective_t3_seats(codex)
    assert active_with_corrupt_review is not None and active_with_corrupt_review.is_active()
    (tmp_path / "t3-seats.json").write_text(
        json.dumps({"version": 1, "enabled": True, "seats": [], "review": {}})
    )
    (tmp_path / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "t3": {"review-main": [{"instance": "codex", "model": "gpt-6", "options": []}]},
            }
        )
    )
    active_doc = effective_t3_seats(codex)
    assert active_doc is not None and active_doc.is_active()
    t3_slots = resolve_t3_slots(active_doc)
    assert t3_slots["review-main"].candidates[0].model == "gpt-6"
    assert t3_slots["review-quick"].inherited_from == "review-main"
    assert t3_slots["review-verify"].inherited_from == "review-main"
    # Existing review-slots.json with empty t3 suppresses legacy t3-seats.json.review.
    (tmp_path / "t3-seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "enabled": True,
                "seats": [],
                "review": {"correctness-reviewer": [{"instance": "codex", "model": "legacy"}]},
            }
        )
    )
    (tmp_path / "review-slots.json").write_text(json.dumps({"version": 1, "t3": {}}))
    assert effective_t3_seats(codex) is None

    # Without review-slots.json, an unmapped legacy role alone does not activate T3 orchestration.
    (tmp_path / "review-slots.json").unlink()
    (tmp_path / "t3-seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "enabled": True,
                "seats": [],
                "review": {"performance-reviewer": [{"instance": "codex", "model": "legacy"}]},
            }
        )
    )
    assert effective_t3_seats(codex) is None

    # Both seats.json and t3-seats.json forbid the 3 new slot IDs and 9 legacy role names.
    for reserved in (*REVIEW_SLOTS, *sorted(LEGACY_REVIEW_ROLES)):
        _write_seats(tmp_path, [_custom_seat(reserved, "grok", "read")])
        with pytest.raises(SeatsFileError, match="reserved"):
            read_seats()
        with pytest.raises(ValidationError, match="reserved"):
            T3SeatsFile.model_validate({"version": 1, "seats": [_t3_seat_dict(reserved)]})


def test_antigravity_clean_account_is_rejected_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from agentnave import accounts

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    sample = APP_FILES / "accounts" / "valid-clean-accounts.json"
    (tmp_path / "accounts.json").write_bytes(sample.read_bytes())
    monkeypatch.setattr(accounts, "sys", SimpleNamespace(platform="win32"))
    with pytest.raises(ValueError, match="Antigravity clean accounts are unsupported on Windows"):
        accounts.resolve("antigravity", "clean-agy")


def test_a_clean_account_is_named_with_its_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clean account never passes for the account it shares quota with (ADR-0144)."""
    from agentnave import accounts

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    sample = APP_FILES / "accounts" / "valid-clean-accounts.json"
    (tmp_path / "accounts.json").write_bytes(sample.read_bytes())
    assert accounts.label_of("work") == "工作"
    assert accounts.label_of("clean-claude-work") == "干净 Claude（与工作共用） · clean"
    assert accounts.label_of("gone") == "gone"


def test_a_clean_account_lists_its_originals_model_quota_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """list_members shows the quota stop a clean account would meet at dispatch (ADR-0144)."""
    from agentnave import members, provider_health

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    sample = APP_FILES / "accounts" / "valid-clean-accounts.json"
    (tmp_path / "accounts.json").write_bytes(sample.read_bytes())
    provider_health.record(tmp_path, "claude", "quota", "m", account="work")
    listings = members._account_listings  # pyright: ignore[reportPrivateUsage]
    listed = {item.id: item for item in listings(provider_health.active(tmp_path), {})}
    assert listed["clean-claude-work"].reason
    assert listed["clean-claude"].reason is None


def test_codex_saved_spellings_meet_across_settings_files() -> None:
    """A seat saved as `X` matches a pool and settings saved as `codex/X`, and the reverse."""
    for listed, seat in (
        ("codex/gpt-6.2-sol", "gpt-6.2-sol"),
        ("gpt-6.2-sol", "codex/gpt-6.2-sol"),
    ):
        parsed = MemberFile.model_validate(
            {
                "version": 1,
                "clis": {
                    "codex": {"allowed_models": [listed], "models": {listed: {"effort": "high"}}}
                },
                "modes": {"task": {"codex": {"models": [], "default": listed}}},
            }
        )
        assert parsed.apply("task", "codex", {"model": seat}, frozenset()) == (
            {"model": seat, "effort": "high"},
            ["effort"],
        )
    # Another route is another model, still outside the pool.
    parsed = MemberFile.model_validate(
        {
            "version": 1,
            "clis": {"codex": {"allowed_models": ["deepseek-v4"], "models": {"deepseek-v4": {}}}},
            "modes": {"task": {"codex": {"models": [], "default": "deepseek-v4"}}},
        }
    )
    with pytest.raises(ValueError, match="not allowed in CLI codex"):
        parsed.apply("task", "codex", {"model": "trae-cn/deepseek-v4"}, frozenset())


def test_quota_snapshot_groups_antigravity_by_family_and_spares_unknown_targets(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave import quota_snapshot

    now = datetime(2026, 12, 10, tzinfo=UTC)
    later = int((now + timedelta(hours=5)).timestamp() * 1000)

    def full(name: str | None, minutes: int = 300) -> dict[str, object]:
        windows = [{"minutes": minutes, "model": None, "used_percent": 100, "resets_at": later}]
        return {"name": name, "windows": windows}

    checked = int(now.timestamp() * 1000)
    (tmp_path / "quota.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "provider": "antigravity",
                        "account": None,
                        "checked_at": checked,
                        "groups": [full("Gemini Models"), full("Other Models")],
                    },
                    {
                        "provider": "codex",
                        "account": None,
                        "checked_at": checked,
                        "groups": [full(None)],
                    },
                ],
            }
        )
    )

    def blocked(provider: str, model: str | None) -> quota_snapshot.QuotaBlock | None:
        return quota_snapshot.blocking(tmp_path, provider, None, model, now=now)

    gemini = blocked("antigravity", "gemini-3.1-pro")
    assert gemini is not None and gemini.reason == (
        "quota exhausted (5-hour) until 2026-12-10T05:00:00Z"
    )
    # The other family's group is not full; a family it cannot tell, or no model, is spared.
    assert blocked("antigravity", "claude-opus-4-6") is None
    assert blocked("antigravity", "hydrogen") is None
    assert blocked("antigravity", None) is None
    # Codex's account windows stop its official models, not one on a third-party route.
    assert blocked("codex", "gpt-5.5") is not None
    assert blocked("codex", "trae-cn/some-model") is None
    # A version it does not know is no snapshot.
    (tmp_path / "quota.json").write_text(json.dumps({"version": 2, "accounts": []}))
    assert blocked("codex", "gpt-5.5") is None


def test_seat_pick_record_turns_a_non_finite_probability_into_null(tmp_path: Path) -> None:
    from agentnave import seat_picks

    seat: seat_picks.PickSeat = {
        "id": "a",
        "name": "A",
        "kind": "worker",
        "probability": float("nan"),
        "candidates": [],
    }
    seat_picks.append(
        host=None,
        mode="agn",
        access="read",
        task="t",
        decider=None,
        outcome="picked",
        seats=[seat],
        picked="a",
        root=tmp_path,
    )
    [path] = (tmp_path / "seat-picks").iterdir()
    assert json.loads(path.read_text(encoding="utf-8"))["seats"][0]["probability"] is None


@pytest.mark.asyncio
async def test_one_seat_selection_reads_each_app_file_once_and_keeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections import Counter
    from datetime import UTC, datetime, timedelta

    from agentnave import provider_health, read_snapshot
    from agentnave.seat_recommendation import recommend

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(AdapterHooks, "is_installed", _installed_cli)
    (tmp_path / "orchestration.json").write_text(json.dumps({"version": 1, "preset": "decision"}))
    _write_seats(
        tmp_path,
        [
            _custom_seat("write-a", "grok", "write"),
            _custom_seat("write-b", "pi", "write"),
            _custom_seat("write-c", "grok", "write", effort="high"),
            _custom_seat("read-only", "grok", "read"),
            _custom_seat("read-cooling", "pi", "read"),
        ],
    )
    provider_health.record(
        tmp_path, "pi", "quota", "shared", datetime.now(UTC) + timedelta(hours=1)
    )
    reads: Counter[str] = Counter()
    original = Path.read_text

    def counted(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.parent == tmp_path:
            reads[path.name] += 1
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    host = Host("codex", "env", "codex")
    listed = list_members(frozenset(), host)
    assert len(listed.orchestration.custom_seats) == 5
    assert reads and max(reads.values()) == 1, reads
    assert read_snapshot._CURRENT.get() is None  # pyright: ignore[reportPrivateUsage]

    _write_seats(
        tmp_path,
        [_custom_seat("read-only", "grok", "read"), _custom_seat("read-cooling", "pi", "read")],
    )
    reads.clear()
    found = await recommend("read the logs", "read", host, frozenset())
    assert found.seat == "read-only" and not found.decision_model_called
    assert reads and max(reads.values()) == 1, reads
    # Nothing outlives the request: the next one reads the files again and sees the change.
    reads.clear()
    _write_seats(tmp_path, [_custom_seat("read-new", "grok", "read")])
    assert (await recommend("read the logs", "read", host, frozenset())).seat == "read-new"
    assert reads["seats.json"] == 1


def test_legacy_antigravity_agent_in_members_json_is_dropped_without_breaking_explicit_reject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saved Antigravity `options.agent` in older members.json is ignored while explicit callers fail."""
    from agentnave.adapters.antigravity import AntigravityAdapter
    from agentnave.models import InvocationRequest

    document = MemberFile.model_validate(
        {
            "version": 1,
            "clis": {
                "antigravity": {
                    "models": {"chosen": {"options": {"agent": "legacy-agent", "sandbox": True}}}
                },
                "claude": {"models": {"chosen": {"options": {"agent": "reviewer"}}}},
            },
            "modes": {
                "task": {
                    "antigravity": {"models": ["chosen"], "default": "chosen"},
                    "claude": {"models": ["chosen"], "default": "chosen"},
                }
            },
        }
    )
    raw_applied, raw_defaults = document.apply("task", "antigravity", {}, frozenset())
    assert raw_applied == {"model": "chosen", "sandbox": True}
    assert "agent" not in raw_defaults
    applied, defaults = apply_member(document, "task", "antigravity", {}, frozenset())
    assert applied == {"model": "chosen", "dangerously_skip_permissions": True}
    assert "agent" not in defaults
    assert (
        "--agent"
        not in AntigravityAdapter()
        .prepare(InvocationRequest("antigravity", "go", tmp_path, provider_options=applied))
        .argv
    )

    # Explicit caller input still fails validation.
    explicit, _ = apply_member(document, "task", "antigravity", {"agent": "explicit"}, frozenset())
    with pytest.raises(ValueError, match="unsupported antigravity options: agent"):
        AntigravityAdapter().prepare(
            InvocationRequest("antigravity", "go", tmp_path, provider_options=explicit)
        )

    # list_members drops the retired key and reports no option error for Antigravity,
    # while keeping Claude's `agent` option intact.
    import shutil

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "members.json").write_text(
        document.model_dump_json(exclude_unset=True), encoding="utf-8"
    )

    def fake_which(name: str, *_args: object, **_kwargs: object) -> str:
        return f"/usr/bin/{name}"

    monkeypatch.setattr(shutil, "which", fake_which)
    listed = list_members(frozenset(), Host("codex", "env", "codex"))
    items = {(item.provider, item.model): item for item in listed.members}
    assert items[("antigravity", "chosen")].options == {"sandbox": True}
    assert items[("antigravity", "chosen")].error is None
    assert items[("claude", "chosen")].options == {"agent": "reviewer"}
    assert items[("claude", "chosen")].error is None
