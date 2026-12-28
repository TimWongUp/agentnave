"""Review depth and reviewer family (ADR-0172); every decision model here is a fake."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fake_cli import write_fake_cli
from mcp import Client
from pydantic import ValidationError

from agentnave import decision_engine, mcp_runtime, provider_health, review_implementers
from agentnave.adapters.base import PreparedCommand
from agentnave.core import InvocationManager
from agentnave.decision_model import (
    Answer,
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
)
from agentnave.host import Host
from agentnave.mcp_server import mcp
from agentnave.models import InvocationRequest, InvocationResult, InvocationStatus
from agentnave.review_depth import ReviewBrief, decide_depth
from agentnave.review_family import Implementer, family_first, model_family, review_family
from agentnave.review_implementers import group_implementers, workspace_implementers
from agentnave.review_settings import review_settings_status
from agentnave.store import TaskRecord
from agentnave.t3_cache import InstanceAvailability, InstanceModels
from agentnave.t3_mcp import T3_RECOMMEND_SEAT_TOOL, t3_tool_definition
from agentnave.t3_recommend import T3RecommendTask, catalog_t3_seats, recommend_t3_seats
from agentnave.t3_seats import T3SeatsFile

_NUMSTAT = "3\t1\tsrc/a.py\n-\t-\tdocs/b.png\n"


class _Decider:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.requests: list[DecisionRequest] = []
        self.depth: Answer | DecisionError = ChoiceAnswer("standard")
        self.waiver: Answer | DecisionError = ChoiceAnswer("none")
        self.failure: Exception | None = None

        def client(_config: object) -> _Decider:
            return self

        monkeypatch.setattr(decision_engine, "client_for_config", client)

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return {"depth": self.depth, "waiver": self.waiver}


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(data))
    return data


@pytest.fixture
def decider(root: Path, monkeypatch: pytest.MonkeyPatch) -> _Decider:
    return _Decider(monkeypatch)


@pytest.mark.parametrize(
    ("model", "family"),
    [
        ("claude-opus-5-5", "Claude"),
        ("opus[1m]", "Claude"),
        ("fable", "Claude"),
        ("gpt-6.1-sol", "GPT"),
        ("o3", "GPT"),
        ("openai/o4-mini", "GPT"),
        ("codex-mini", "GPT"),
        ("google/gemini-3.5-pro", "Gemini"),
        ("x-ai/grok-5", "Grok"),
        ("deepseek/deepseek-v4", "DeepSeek"),
        ("deepseek-r1-distill-qwen", "DeepSeek"),
        ("anthropic/unreleased", "Claude"),
        ("glm-5.1", "GLM"),
        ("opusculum", None),
        ("orion-1", None),
        ("", None),
        (None, None),
    ],
)
def test_family_comes_from_the_model_name(model: str | None, family: str | None) -> None:
    assert model_family(model) == family


def test_other_known_families_go_first_in_the_users_order() -> None:
    models = ["claude-opus-5-5", "mystery", "gpt-6", "gemini-3.5-pro", "sonnet"]
    assert family_first(models, lambda m: m, frozenset({"Claude"})) == [
        "gpt-6",
        "gemini-3.5-pro",
        "claude-opus-5-5",
        "mystery",
        "sonnet",
    ]
    assert family_first(models, lambda m: m, frozenset()) == models


def test_receipt_never_claims_a_cross_family_review_it_cannot_confirm() -> None:
    gpt, mystery = Implementer("gpt-6", "caller"), Implementer("mystery", "task")
    assert review_family("opus", [gpt])["relation"] == "different"
    assert "review record" not in review_family("opus", [gpt])["note"]
    same = review_family("gpt-6-mini", [gpt, mystery])
    assert same["relation"] == "same" and "review record" in same["note"]
    partly = review_family("opus", [gpt, mystery])
    assert partly["relation"] == "unknown" and "mystery" in partly["note"]
    none = review_family("opus", [])
    assert none["relation"] == "unknown" and "configured order" in none["note"]
    named = review_family("gpt-6", [gpt], named=True)
    assert "not reordered" in named["note"] and "no candidate" not in named["note"]


@pytest.mark.asyncio
async def test_depth_request_holds_title_description_and_line_counts_only(
    decider: _Decider,
) -> None:
    brief = ReviewBrief(numstat=_NUMSTAT, description="Why it changes")
    found = await decide_depth("Fix a race", brief)
    assert found["depth"] == "standard" and found.get("slots") == ["review-main"]
    assert found["decided_by"] == "decision_model" and found["decision_model_called"]
    [request] = decider.requests
    assert request.input == (
        "Title: Fix a race\n\nDescription:\nWhy it changes\n\n"
        "Files (added, deleted, path):\n+3 -1 src/a.py\n+- -- docs/b.png"
    )
    depth = request.questions["depth"]
    assert isinstance(depth, Choice)
    assert list(depth.options) == ["waived", "quick", "standard", "deep"]
    for diff in ("diff --git a/x b/x\n+secret", "3\t1\ta.py\n+secret = 1", "  \n"):
        with pytest.raises(ValidationError):
            ReviewBrief(numstat=diff)


@pytest.mark.asyncio
async def test_waiver_needs_a_permitted_ground_and_the_whole_change(decider: _Decider) -> None:
    decider.depth = ChoiceAnswer("waived")
    brief = ReviewBrief(numstat=_NUMSTAT)
    decider.waiver = ChoiceAnswer("none")
    found = await decide_depth("t", brief)
    assert found["depth"] == "quick" and found.get("slots") == ["review-quick"]
    for answer in (
        ChoiceAnswer("invented"),
        DecisionError("bad_response", "no answer"),
    ):
        decider.waiver = answer
        found = await decide_depth("t", brief)
        assert found["depth"] == "standard" and found.get("slots") == ["review-main"]
        assert found["decided_by"] == "fallback" and "error" in found

    decider.waiver = ChoiceAnswer("typo")
    waived = await decide_depth("t", brief)
    assert waived["depth"] == "waived" and "slots" not in waived
    assert "typo" in waived["reason"].lower()
    assert waived["record"].startswith("Review waived, no independent review took place")

    many = "".join(f"1\t1\tsrc/some/long/directory/file_{i}.py\n" for i in range(500))
    for partial in (
        ReviewBrief(numstat=many),
        ReviewBrief(numstat=_NUMSTAT, description="x" * 5000),
    ):
        assert (await decide_depth("t", partial))["depth"] == "quick"
    assert "more files" in str(decider.requests[-2].input)
    assert (await decide_depth("t" * 400, brief))["depth"] == "quick"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        DecisionError("network", "timed out"),
        DecisionError("no_key", "no key"),
        TimeoutError("slow"),
        ValueError("odd"),
    ],
)
async def test_failed_decision_is_standard_and_says_so(
    decider: _Decider, failure: Exception
) -> None:
    decider.failure = failure
    found = await decide_depth("t", ReviewBrief(numstat=_NUMSTAT))
    assert found["depth"] == "standard" and found["decided_by"] == "fallback"
    assert str(failure) in found.get("error", {}).get("message", "")
    assert "no usable answer" in found["record"]
    deep = await decide_depth("t", ReviewBrief(numstat=_NUMSTAT, minimum="deep"))
    assert deep["depth"] == "deep" and "error" in deep


@pytest.mark.asyncio
async def test_unlisted_depth_and_bad_config_are_standard(decider: _Decider, root: Path) -> None:
    brief = ReviewBrief(numstat=_NUMSTAT)
    for answer in (ChoiceAnswer("none"), DecisionError("bad_response", "x")):
        decider.depth = answer
        found = await decide_depth("t", brief)
        assert found["depth"] == "standard" and found["decided_by"] == "fallback"
    asked = len(decider.requests)
    (root / "decision-model.json").write_text("{")
    broken = await decide_depth("t", brief)
    assert broken["depth"] == "standard" and not broken["decision_model_called"]
    assert broken.get("error", {}).get("code") == "config_error"
    assert len(decider.requests) == asked


@pytest.mark.asyncio
async def test_minimum_only_ever_raises_the_depth(decider: _Decider) -> None:
    decider.depth, decider.waiver = ChoiceAnswer("waived"), ChoiceAnswer("comment")
    raised = await decide_depth("t", ReviewBrief(numstat=_NUMSTAT, minimum="quick"))
    assert raised["depth"] == "quick" and raised["decided_by"] == "minimum"
    assert "Raised from waived" in raised["reason"]
    decider.depth = ChoiceAnswer("deep")
    kept = await decide_depth("t", ReviewBrief(numstat=_NUMSTAT, minimum="standard"))
    assert kept["depth"] == "deep" and kept["decided_by"] == "decision_model"
    assert kept.get("slots") == ["review-main", "review-verify"]


# --- AgentNave path ---------------------------------------------------------------------------


def _local_slots(root: Path, *models: str) -> None:
    choices = [{"provider": "claude", "model": model} for model in models]
    main: dict[str, object] = {**choices[0], "fallbacks": choices[1:]}
    (root / "review-slots.json").write_text(
        json.dumps({"version": 1, "local": {"review-main": main}})
    )


@pytest.fixture
def boss(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An AgentNave boss with one fake CLI that runs any model; returns the checkout."""
    monkeypatch.setattr(mcp_runtime, "HOST", Host("codex", "env", "codex"))
    write_fake_cli(
        tmp_path,
        "claude",
        "import json, sys\n"
        "sys.stdin.read()\n"
        "print(json.dumps({'type': 'result', 'result': 'ok', 'session_id': 's-' + str(id(sys)),"
        " 'num_turns': 1, 'is_error': False}))\n",
    )
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    (root / "orchestration.json").write_text('{"version": 1, "preset": "split"}')
    repo = tmp_path / "repo"
    repo.mkdir()
    for command in (
        ["init", "-q"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a"],
    ):
        subprocess.run(["git", *command], cwd=repo, check=True, timeout=20)
    return repo


async def _run(client: Client, cwd: Path | str, **task: Any) -> dict[str, Any]:
    result = await client.call_tool(
        "start_agent",
        {
            "tasks": [{"role": "check", "prompt": "go", **task}],
            "cwd": str(cwd),
            "manager_session_id": "boss-1",
        },
    )
    assert not result.is_error, result.content
    started = cast(dict[str, Any], result.structured_content)
    waited = await client.call_tool(
        "wait", {"ids": [started["invocation_id"]], "manager_session_id": "boss-1"}
    )
    update = cast(dict[str, Any], waited.structured_content)["updates"][0]
    assert update["status"] == "succeeded", update
    return {**update, **started}


async def _write(client: Client, cwd: Path, model: str, **task: Any) -> dict[str, Any]:
    return await _run(
        client,
        cwd,
        provider="claude",
        provider_options={"model": model},
        access="write",
        **task,
    )


@pytest.mark.asyncio
async def test_review_counts_every_writer_of_the_isolated_directory(boss: Path, root: Path) -> None:
    _local_slots(root, "opus", "gpt-6", "gemini-3.5-pro")
    async with Client(mcp) as client:
        await _write(client, boss, "gemini-3.5-pro")  # another change in the shared checkout
        first = await _write(client, boss, "sonnet", isolation={})
        change = Path(first["isolation"]["cwd"])
        await _write(client, change, "gpt-6-mini")
        review = await _run(client, change, seat="review-main")
        assert review["model"] == "gemini-3.5-pro"
        assert review["review_family"]["relation"] == "different"
        assert {item["model"] for item in review["review_family"]["implementers"]} == {
            "sonnet",
            "gpt-6-mini",
        }
        assert review["seat_fallback"]["position"] == 2
        assert [item["model"] for item in review["seat_fallback"]["skipped"]] == ["opus", "gpt-6"]

        # Without another family the user's order holds, and the receipt says why.
        provider_health.record(root, "claude", "quota", "gemini-3.5-pro")
        same = await _run(client, change, seat="review-main")
        assert same["model"] == "opus" and same["review_family"]["relation"] == "same"
        assert "review record" in same["review_family"]["note"]
        assert [item["model"] for item in same["seat_fallback"]["skipped"]] == ["gemini-3.5-pro"]


@pytest.mark.asyncio
async def test_named_and_forwarded_writers_outrank_the_shared_checkout(
    boss: Path, root: Path
) -> None:
    _local_slots(root, "opus", "gpt-6")
    async with Client(mcp) as client:
        unknown = await _run(client, boss, seat="review-main")
        assert unknown["model"] == "opus" and "seat_fallback" not in unknown
        assert unknown["review_family"]["relation"] == "unknown"

        claude = await _write(client, boss, "sonnet")
        local = await _run(client, boss, seat="review-main")
        assert local["model"] == "gpt-6"

        gpt = await _write(client, boss, "gpt-6-mini")
        for extra in (
            {"implementers": ["gpt-6-mini"]},
            {"implementers": [gpt["invocation_id"]]},
            {"forward": [gpt["message_id"]]},
        ):
            named = await _run(client, boss, seat="review-main", **extra)
            assert named["model"] == "opus", named
            assert [item["model"] for item in named["review_family"]["implementers"]] == [
                "gpt-6-mini"
            ]
        # A model name alone does not say whose change it is: the newest writer still counts.
        added = await _run(client, boss, seat="review-main", implementers=["sonnet"])
        assert added["review_family"]["relation"] == "same", added
        assert {
            item["model"]: item["source"] for item in added["review_family"]["implementers"]
        } == {"sonnet": "caller", "gpt-6-mini": "latest_task"}
        assert "only the newest writing task" in added["review_family"]["note"]
        both = await _run(
            client,
            boss,
            seat="review-main",
            implementers=[claude["invocation_id"], "gpt-6"],
        )
        assert both["model"] == "opus" and both["review_family"]["relation"] == "same"

        chosen = await _run(
            client,
            boss,
            seat="review-main",
            provider="claude",
            provider_options={"model": "gpt-6"},
            implementers=["gpt-6"],
        )
        assert chosen["model"] == "gpt-6" and chosen["review_family"]["relation"] == "same"
        assert "not reordered" in chosen["review_family"]["note"]


@pytest.mark.asyncio
async def test_implementers_are_checked_before_anything_starts(boss: Path, root: Path) -> None:
    _local_slots(root, "opus")
    missing = "00000000-0000-4000-8000-000000000000"
    async with Client(mcp) as client:
        for task, message in (
            ({"provider": "claude", "implementers": ["gpt-6"]}, "review slot"),
            ({"seat": "review-main", "implementers": [missing]}, "not a task of this workspace"),
            (
                {"seat": "review-main", "implementers": ["gpt-6"], "session_id": "s"},
                "keeps its reviewer",
            ),
        ):
            result = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "prompt": "go", **task}],
                    "cwd": str(boss),
                    "manager_session_id": "boss-1",
                },
            )
            assert result.is_error and message in str(result.content)


@pytest.mark.asyncio
async def test_auto_seat_with_implementers_asks_no_decision_model(
    boss: Path, root: Path, decider: _Decider
) -> None:
    (root / "seats.json").write_text('{"version": 1, "picker": "decision"}')
    item = {
        "role": "check",
        "prompt": "go",
        "seat": "auto",
        "access": "read",
        "implementers": ["gpt-6"],
    }
    async with Client(mcp) as client:
        for tasks in ([item], [item, {"role": "check", "prompt": "go", "access": "read"}]):
            result = await client.call_tool(
                "start_agent",
                {"tasks": tasks, "cwd": str(boss), "manager_session_id": "boss-1"},
            )
            assert result.is_error and "review slot" in str(result.content)
    task = T3RecommendTask(task="t", access="read", seat="auto", implementers=["gpt-6"])
    with pytest.raises(Exception, match="review slot"):
        await recommend_t3_seats([task], _t3(root, "gpt-6"))
    assert not decider.requests


@pytest.mark.asyncio
async def test_shared_checkout_counts_its_own_undeclared_and_failed_writers(
    boss: Path, root: Path, tmp_path: Path
) -> None:
    _local_slots(root, "opus", "gpt-6")

    async def implementers(client: Client, cwd: Path) -> list[str]:
        review = await _run(client, cwd, seat="review-main")
        return [item["model"] for item in review["review_family"].get("implementers", [])]

    async with Client(mcp) as client:
        # Without a declared access the task was free to write.
        await _run(client, boss, provider="claude", provider_options={"model": "gpt-6-mini"})
        assert await implementers(client, boss) == ["gpt-6-mini"]
        # A plain parent directory is not the checkout of the repository inside it.
        assert await implementers(client, tmp_path) == []

        launched = tmp_path / "launched"
        write_fake_cli(
            tmp_path,
            "claude",
            f"import pathlib, sys\nsys.stdin.read()\npathlib.Path({str(launched)!r}).touch()\n"
            "sys.exit(3)\n",
        )
        failed = await client.call_tool(
            "start_agent",
            {
                "tasks": [
                    {
                        "role": "check",
                        "prompt": "go",
                        "provider": "claude",
                        "provider_options": {"model": "sonnet"},
                        "access": "write",
                    }
                ],
                "cwd": str(boss),
                "manager_session_id": "boss-1",
            },
        )
        handle = cast(dict[str, Any], failed.structured_content)["invocation_id"]
        await client.call_tool("wait", {"ids": [handle], "manager_session_id": "boss-1"})
        assert launched.exists()
        started = await client.call_tool(
            "start_agent",
            {
                "tasks": [{"role": "check", "prompt": "go", "seat": "review-main"}],
                "cwd": str(boss),
                "manager_session_id": "boss-1",
            },
        )
        family = cast(dict[str, Any], started.structured_content)["review_family"]
        assert [item["model"] for item in family["implementers"]] == ["sonnet"]


def _saved(**task: Any) -> TaskRecord:
    return TaskRecord.model_validate(
        {
            "id": "t",
            "provider": "claude",
            "model": "m",
            "cwd": "/",
            "prompt": "",
            "time": "",
            **task,
        }
    )


def test_only_a_task_that_certainly_never_ran_is_left_out() -> None:
    wrote = review_implementers._wrote  # pyright: ignore[reportPrivateUsage]
    assert wrote(_saved(access="write", status="failed", error="provider_error: x"))
    assert wrote(_saved(access="write", status="failed", error="launch_error: pipe closed"))
    assert not wrote(_saved(access="write", status="failed", never_started=True))
    assert not wrote(_saved(access="write", status="failed", error="start_failed"))
    assert not wrote(_saved(access="read")) and not wrote(_saved(seat="review-main"))
    assert wrote(_saved(role="review-main"))
    assert wrote(_saved(seat="worker-easy", role="security-reviewer"))
    assert not wrote(_saved(seat="review-main", role="check permissions"))
    assert not wrote(_saved(role="security-reviewer"))
    assert "never_started" not in _saved().model_dump()


@pytest.mark.asyncio
async def test_newest_writer_is_this_bosss_own_and_a_worker_brings_its_whole_team(
    boss: Path,
) -> None:
    def record(key: str, *tasks: TaskRecord) -> SimpleNamespace:
        return SimpleNamespace(state=SimpleNamespace(id=key, kind="task", tasks=list(tasks)))

    def wrote(model: str, time: str, **task: Any) -> TaskRecord:
        return _saved(id=model, model=model, time=time, cwd=str(boss), access="write", **task)

    team = [
        wrote("lead", "2", swarm_role="sub_boss", invocation_id="L"),
        wrote("sonnet", "3", swarm_role="worker", parent_invocation_id="L"),
        wrote("gpt-6", "4", swarm_role="worker", parent_invocation_id="L"),
    ]
    records = {
        "own": [record("a", wrote("grok-5", "1")), record("b", *team)],
        "handed-over": [record("c", wrote("kimi-k3", "9"))],
    }

    def workspace_records(key: str) -> list[SimpleNamespace]:
        return records[key]

    conversations = cast(
        Any, SimpleNamespace(task_invocations={}, workspace_records=workspace_records)
    )

    async def models(*names: str, own: str) -> set[str]:
        found = await workspace_implementers(conversations, records, names, own=own, cwd=boss)
        return {item.model for item in found}

    assert await models(own="own") == {"sonnet", "gpt-6"}
    assert await models("opus", own="own") == {"opus", "sonnet", "gpt-6"}
    assert await models(own="handed-over") == {"kimi-k3"}

    # A lead without writing workers wrote the change itself, whatever model it adds.
    def group(*parents: str) -> set[str]:
        found = group_implementers(conversations, "own", team[0], parents, ["opus"])
        return {item.model for item in found}

    assert group("L") == {"opus", "sonnet", "gpt-6"}
    assert group("no-workers") == {"opus", "lead"}


@pytest.mark.asyncio
async def test_missing_executable_is_recorded_as_never_started(tmp_path: Path) -> None:
    manager = InvocationManager()

    async def run(spawned: bool) -> InvocationResult:
        request = InvocationRequest(provider="claude", prompt="x", cwd=tmp_path)
        argv = (sys.executable, "-c", "raise SystemExit(3)") if spawned else (str(tmp_path / "no"),)
        handle = manager.start(request, prepared=PreparedCommand(argv=argv, cwd=tmp_path))
        result = await manager.wait(handle)
        assert result is not None
        return result

    try:
        missing = await run(spawned=False)
        assert missing.status is InvocationStatus.FAILED and missing.never_started
        assert not (await run(spawned=True)).never_started
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_recommend_seat_judges_depth_without_a_seat(
    boss: Path, root: Path, decider: _Decider
) -> None:
    arguments: dict[str, Any] = {
        "task": "Fix a comment",
        "access": "read",
        "review": {"numstat": _NUMSTAT, "minimum": "quick"},
        "manager_session_id": "boss-1",
    }
    async with Client(mcp) as client:
        refused = await client.call_tool("recommend_seat", arguments)
        assert refused.is_error and "not_enabled" in str(refused.content)
        assert not decider.requests

        (root / "seats.json").write_text('{"version": 1, "picker": "decision"}')
        tools = {tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools}
        assert "review" in tools["recommend_seat"].input_schema["properties"]
        result = await client.call_tool("recommend_seat", arguments)
        assert not result.is_error, result.content
        payload = cast(dict[str, Any], result.structured_content)
        assert payload["review"]["depth"] == "standard" and "seat" not in payload
        assert "start_agent" in payload["next"]

        decider.depth, decider.waiver = ChoiceAnswer("waived"), ChoiceAnswer("comment")
        result = await client.call_tool(
            "recommend_seat", {**arguments, "review": {"numstat": _NUMSTAT}}
        )
        waived = cast(dict[str, Any], result.structured_content)
        assert waived["review"]["depth"] == "waived" and "slots" not in waived["review"]
        assert "Dispatch no reviewer" in waived["next"]
        listed = await client.call_tool("list_invocations", {})
        assert not cast(dict[str, Any], listed.structured_content).get("invocations")

        write = await client.call_tool("recommend_seat", {**arguments, "access": "write"})
        assert write.is_error

        asked = len(decider.requests)
        (root / "seats.json").write_text("{")
        broken = await client.call_tool("recommend_seat", arguments)
        assert broken.is_error and "config_error" in str(broken.content)
        assert "picker=boss" not in str(broken.content) and len(decider.requests) == asked


# --- T3 Code path -----------------------------------------------------------------------------


def _t3(root: Path, *models: str) -> T3SeatsFile:
    main: list[dict[str, object]] = [
        {"instance": f"i-{model}", "model": model, "options": []} for model in models
    ]
    (root / "review-slots.json").write_text(json.dumps({"version": 1, "t3": {"review-main": main}}))
    return T3SeatsFile.model_validate({"version": 1, "enabled": True, "seats": []})


def _review(*implementers: str) -> T3RecommendTask:
    return T3RecommendTask(
        task="review",
        access="read",
        seat="review-main",
        implementers=list(implementers) if implementers else None,
    )


@pytest.mark.asyncio
async def test_t3_review_targets_follow_the_same_family_rule(root: Path) -> None:
    doc = _t3(root, "claude-opus-5-5", "gpt-6", "gemini-3.5-pro")
    down: set[str] = set()

    def probe(_instance: str, model: str) -> InstanceAvailability:
        if model in down:
            return InstanceAvailability(available=False, reason="quota", by="quota")
        return InstanceAvailability(available=True)

    async def pick(*implementers: str) -> tuple[list[str], list[str], dict[str, Any]]:
        payload = await recommend_t3_seats([_review(*implementers)], doc, probe_instance=probe)
        [item] = payload.get("results", [])
        candidates = item.get("candidates", [])
        return (
            [entry["target"]["model"] for entry in candidates],
            [entry.get("family_relation", "") for entry in candidates],
            cast(dict[str, Any], item.get("review_family")),
        )

    models, relations, family = await pick("sonnet", "gpt-6-mini")
    assert models == ["gemini-3.5-pro", "claude-opus-5-5", "gpt-6"]
    assert relations == ["different", "same", "same"] and family["relation"] == "different"

    down.add("gemini-3.5-pro")
    models, _, family = await pick("sonnet", "gpt-6-mini")
    assert models == ["claude-opus-5-5", "gpt-6"] and family["relation"] == "same"

    down.clear()
    models, relations, family = await pick()
    assert models == ["claude-opus-5-5", "gpt-6", "gemini-3.5-pro"]
    assert set(relations) == {"unknown"} and "configured order" in family["note"]


@pytest.mark.asyncio
async def test_t3_family_comes_from_the_target_t3_receives(root: Path) -> None:
    doc = _t3(root, "claude-opus-5-5", "unreleased")
    listed = InstanceModels("codex", frozenset({"codex/unreleased"}))

    def models(_instance: str) -> InstanceModels:
        return listed

    def ok(_instance: str, _model: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    payload = await recommend_t3_seats(
        [_review("sonnet")], doc, probe_instance=ok, read_models=models
    )
    [item] = payload.get("results", [])
    assert [
        (entry["target"]["model"], entry.get("family_relation"))
        for entry in item.get("candidates", [])
    ] == [("codex/unreleased", "different"), ("claude-opus-5-5", "same")]
    assert item.get("review_family", {}).get("reviewer_model") == "codex/unreleased"


@pytest.mark.asyncio
async def test_t3_judges_depth_alone_and_beside_other_items(root: Path, decider: _Decider) -> None:
    doc = _t3(root, "claude-opus-5-5")

    def ok(_instance: str, _model: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    depth = T3RecommendTask(task="t", access="read", review=ReviewBrief(numstat=_NUMSTAT))
    with pytest.raises(Exception, match="not_enabled"):
        await recommend_t3_seats([depth], doc, probe_instance=ok)
    assert not decider.requests

    (root / "seats.json").write_text('{"version": 1, "picker": "decision"}')
    payload = await recommend_t3_seats([depth, _review("gpt-6")], doc, probe_instance=ok)
    first, second = payload.get("results", [])
    assert first["status"] == "review_depth" and "candidates" not in first
    assert first.get("review", {}).get("slots") == ["review-main"]
    assert second["status"] == "selected"
    assert "recommend_seat again" in payload["next"]

    decider.depth, decider.waiver = ChoiceAnswer("waived"), ChoiceAnswer("release")
    alone = await recommend_t3_seats([depth], doc, probe_instance=ok)
    assert "Dispatch no reviewer" in alone["next"] and "delegate_task" not in alone["next"]

    for extra in ({"seat": "review-main"}, {"access": "write"}, {"implementers": ["gpt-6"]}):
        mixed = T3RecommendTask.model_validate(
            {"task": "t", "access": "read", "review": {"numstat": _NUMSTAT}, **extra}
        )
        with pytest.raises(Exception, match="only judges a depth"):
            await recommend_t3_seats([mixed], doc, probe_instance=ok)
    with pytest.raises(Exception, match="needs a review slot"):
        await recommend_t3_seats(
            [T3RecommendTask(task="t", access="read", implementers=["gpt-6"])],
            doc,
            probe_instance=ok,
        )


# --- The two review switches (review-settings.json) -------------------------------------------

# The tray refuses the same files (apps/tray/src/review_settings/tests.rs).
_BROKEN_SETTINGS = [
    "{",
    "[]",
    "{}",
    '{"version": 2}',
    '{"version": true}',
    '{"version": 1, "auto_depth": 1}',
    '{"version": 1, "auto_depth": null}',
    '{"version": 1, "prefer_different_family": "true"}',
    '{"version": 1, "other": true}',
]


def _settings(root: Path, **switches: bool) -> None:
    (root / "review-settings.json").write_text(json.dumps({"version": 1, **switches}))


def _picker(root: Path, picker: str) -> None:
    (root / "seats.json").write_text(json.dumps({"version": 1, "picker": picker}))


def _available(_instance: str, _model: str) -> InstanceAvailability:
    return InstanceAvailability(available=True)


async def _structured(client: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    return cast(dict[str, Any], result.structured_content)


@pytest.mark.parametrize("picker", ["boss", "decision"])
@pytest.mark.parametrize("saved", [None, True, False])
def test_an_untouched_switch_follows_the_picker(
    root: Path, picker: str, saved: bool | None
) -> None:
    _picker(root, picker)
    assert review_settings_status().auto_depth is (picker == "decision")
    _settings(root, prefer_different_family=False)
    status = review_settings_status()
    assert status.auto_depth is (picker == "decision"), "the other switch does not fix this one"
    assert status.prefer_different_family is False
    if saved is not None:
        _settings(root, auto_depth=saved)
        status = review_settings_status()
        assert (status.auto_depth, status.prefer_different_family) == (saved, True)


@pytest.mark.parametrize("content", _BROKEN_SETTINGS)
def test_a_broken_settings_file_is_an_error_and_never_the_defaults(
    root: Path, content: str
) -> None:
    _picker(root, "decision")
    (root / "review-settings.json").write_text(content)
    status = review_settings_status()
    assert status.auto_depth is None and status.prefer_different_family is None
    assert "review-settings.json" in (status.error or "")
    assert (root / "review-settings.json").read_text() == content


def test_an_unreadable_settings_file_is_an_error_too(root: Path) -> None:
    (root / "review-settings.json").mkdir()
    assert "review-settings.json" in (review_settings_status().error or "")


def test_a_broken_seat_table_only_hides_a_switch_that_follows_it(root: Path) -> None:
    (root / "seats.json").write_text("{")
    status = review_settings_status()
    assert status.auto_depth is None and "seats.json" in (status.error or "")
    assert status.prefer_different_family is True
    _settings(root, auto_depth=True)
    assert review_settings_status().model_dump(exclude_none=True) == {
        "auto_depth": True,
        "prefer_different_family": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("picker", ["boss", "decision"])
@pytest.mark.parametrize("auto_depth", [True, False])
async def test_boss_judges_depth_by_its_own_switch(
    boss: Path, root: Path, decider: _Decider, picker: str, auto_depth: bool
) -> None:
    _picker(root, picker)
    _settings(root, auto_depth=auto_depth)
    depth: dict[str, Any] = {"task": "t", "access": "read", "review": {"numstat": _NUMSTAT}}
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools(cache_mode="refresh")).tools}
        assert ("recommend_seat" in tools) == (picker == "decision" or auto_depth)
        if picker == "boss" and auto_depth:
            tool = tools["recommend_seat"]
            assert "review" in tool.input_schema["required"]
            assert tool.input_schema["properties"]["review"]["type"] == "object"
            assert "does not pick ordinary seats" in (tool.description or "")
        listed = await _structured(client, "list_members")
        assert listed["review_settings"] == {
            "auto_depth": auto_depth,
            "prefer_different_family": True,
        }
        result = await client.call_tool("recommend_seat", depth)
        if auto_depth:
            assert not result.is_error, result.content
            assert cast(dict[str, Any], result.structured_content)["review"]["depth"] == "standard"
        else:
            assert result.is_error and "not_enabled" in str(result.content)
        assert len(decider.requests) == int(auto_depth)
        if picker == "boss":
            # The review switch never opens the selection of ordinary seats.
            ordinary = await client.call_tool("recommend_seat", {"task": "t", "access": "read"})
            assert ordinary.is_error and "not_enabled" in str(ordinary.content)
            auto = await client.call_tool(
                "start_agent",
                {
                    "tasks": [{"role": "check", "prompt": "x", "seat": "auto", "access": "read"}],
                    "cwd": str(boss),
                },
            )
            assert auto.is_error and "picker=boss" in str(auto.content)
            assert len(decider.requests) == int(auto_depth)


@pytest.mark.asyncio
async def test_the_switches_apply_from_the_next_call(
    boss: Path, root: Path, decider: _Decider
) -> None:
    _picker(root, "boss")
    depth: dict[str, Any] = {"task": "t", "access": "read", "review": {"numstat": _NUMSTAT}}
    async with Client(mcp) as client:
        for on in (True, False, True):
            _settings(root, auto_depth=on)
            assert (await client.call_tool("recommend_seat", depth)).is_error is not on
        _settings(root, auto_depth=True)
        (root / "orchestration.json").write_text('{"version": 1, "preset": "meetings"}')
        meetings = await client.list_tools(cache_mode="refresh")
        assert "recommend_seat" not in [tool.name for tool in meetings.tools]
        listed = await _structured(client, "list_members")
        assert listed["review_settings"]["auto_depth"] is False
        refused = await client.call_tool("recommend_seat", depth)
        assert refused.is_error and "not_enabled" in str(refused.content)
    assert len(decider.requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_review_depth_without_ordinary_orchestration(
    boss: Path, root: Path, decider: _Decider, explicit: bool
) -> None:
    _picker(root, "boss" if explicit else "decision")
    if explicit:
        _settings(root, auto_depth=True)
    (root / "orchestration.json").write_text('{"version": 1, "preset": "off"}')
    async with Client(mcp) as client:
        listed = await _structured(client, "list_members")
        assert listed["review_settings"]["auto_depth"] is True
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert "review" in tools["recommend_seat"].input_schema["required"]
        task = {"task": "t", "access": "read"}
        ordinary = await client.call_tool("recommend_seat", task)
        assert ordinary.is_error and not decider.requests
        review = await client.call_tool("recommend_seat", {**task, "review": {"numstat": _NUMSTAT}})
        assert not review.is_error and len(decider.requests) == 1


@pytest.mark.asyncio
async def test_boss_keeps_the_saved_order_when_the_family_switch_is_off(
    boss: Path, root: Path
) -> None:
    _local_slots(root, "opus", "gpt-6")
    _settings(root, prefer_different_family=False)
    async with Client(mcp) as client:
        first = await _run(client, boss, seat="review-main", implementers=["sonnet"])
        assert first["model"] == "opus" and "seat_fallback" not in first
        family = first["review_family"]
        assert family["relation"] == "same" and "review record" in family["note"]
        assert "turned off" in family["note"] and "no candidate" not in family["note"]

        # Unavailability still moves on, and the relation stays honest.
        provider_health.record(root, "claude", "quota", "opus")
        second = await _run(client, boss, seat="review-main", implementers=["sonnet"])
        assert second["model"] == "gpt-6" and second["seat_fallback"]["position"] == 1
        assert second["review_family"]["relation"] == "different"

        provider_health.clear(root, "claude")
        _settings(root, prefer_different_family=True)
        third = await _run(client, boss, seat="review-main", implementers=["sonnet"])
        assert third["model"] == "gpt-6"


@pytest.mark.asyncio
async def test_broken_settings_stop_reviews_only(boss: Path, root: Path, decider: _Decider) -> None:
    _local_slots(root, "opus", "gpt-6")
    _picker(root, "decision")
    (root / "review-settings.json").write_text("{")
    async with Client(mcp) as client:
        listed = await _structured(client, "list_members")
        assert list(listed["review_settings"]) == ["error"]
        assert listed["orchestration"]["picker"] == "decision" and "review-main" in listed["review"]
        review = await client.call_tool(
            "start_agent",
            {"tasks": [{"role": "check", "prompt": "r", "seat": "review-main"}], "cwd": str(boss)},
        )
        assert review.is_error and "review-settings.json" in str(review.content)
        depth = await client.call_tool(
            "recommend_seat", {"task": "t", "access": "read", "review": {"numstat": _NUMSTAT}}
        )
        assert depth.is_error and "config_error" in str(depth.content)
        assert not decider.requests
        # Work without a review slot, and a reviewer the user names, never read the file.
        await _write(client, boss, "sonnet")
        named = await _run(
            client,
            boss,
            seat="review-main",
            provider="claude",
            provider_options={"model": "sonnet"},
            implementers=["opus"],
        )
        assert (
            named["model"] == "sonnet" and "named this reviewer" in named["review_family"]["note"]
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize("picker", ["boss", "decision"])
@pytest.mark.parametrize("auto_depth", [True, False])
async def test_t3_judges_depth_by_its_own_switch(
    root: Path, decider: _Decider, picker: str, auto_depth: bool, child: bool
) -> None:
    doc = _t3(root, "claude-opus-5-5")
    _picker(root, picker)
    _settings(root, auto_depth=auto_depth)
    catalog = catalog_t3_seats(doc, mode="split", probe_instance=_available, child=child)
    assert catalog.get("review_settings") == {
        "auto_depth": auto_depth,
        "prefer_different_family": True,
    }
    description = t3_tool_definition(T3_RECOMMEND_SEAT_TOOL).description or ""
    assert ("for a review depth" in description) == auto_depth
    depth = T3RecommendTask(task="t", access="read", review=ReviewBrief(numstat=_NUMSTAT))
    if auto_depth:
        payload = await recommend_t3_seats([depth], doc, probe_instance=_available, child=child)
        [item] = payload.get("results", [])
        assert item["status"] == "review_depth"
    else:
        with pytest.raises(Exception, match="not_enabled"):
            await recommend_t3_seats([depth], doc, probe_instance=_available, child=child)
    assert len(decider.requests) == int(auto_depth)
    if picker == "boss":
        seatless = T3RecommendTask(task="t", access="read")
        with pytest.raises(Exception, match="seat_required"):
            await recommend_t3_seats([seatless], doc, probe_instance=_available, child=child)
        assert len(decider.requests) == int(auto_depth)


@pytest.mark.asyncio
async def test_t3_keeps_the_saved_order_when_the_family_switch_is_off(root: Path) -> None:
    doc = _t3(root, "claude-opus-5-5", "gpt-6")
    _settings(root, prefer_different_family=False)
    payload = await recommend_t3_seats([_review("sonnet")], doc, probe_instance=_available)
    [item] = payload.get("results", [])
    assert [
        (entry["target"]["model"], entry.get("family_relation"))
        for entry in item.get("candidates", [])
    ] == [("claude-opus-5-5", "same"), ("gpt-6", "different")]
    family = item.get("review_family")
    assert family is not None and family["relation"] == "same"
    assert "turned off" in family["note"] and "no candidate" not in family["note"]


@pytest.mark.asyncio
async def test_t3_broken_settings_stop_reviews_only(root: Path, decider: _Decider) -> None:
    _t3(root, "claude-opus-5-5")
    seat: dict[str, object] = {
        "id": "worker-easy",
        "kind": "worker",
        "role": "work",
        "description": "work",
        "access": "write",
        "difficulty": "easy",
        "candidates": [{"instance": "i", "model": "gpt-6", "options": []}],
    }
    doc = T3SeatsFile.model_validate({"version": 1, "enabled": True, "seats": [seat]})
    _picker(root, "decision")
    (root / "review-settings.json").write_text("{")
    catalog = catalog_t3_seats(doc, mode="split", probe_instance=_available)
    assert list(catalog.get("review_settings", {})) == ["error"] and catalog.get("review")
    depth = T3RecommendTask(task="t", access="read", review=ReviewBrief(numstat=_NUMSTAT))
    for item in (_review("sonnet"), depth):
        with pytest.raises(Exception, match=r"config_error: .*review-settings\.json"):
            await recommend_t3_seats([item], doc, probe_instance=_available)
    ordinary = T3RecommendTask(task="t", access="write", seat="worker-easy")
    payload = await recommend_t3_seats([ordinary], doc, probe_instance=_available)
    assert payload.get("results", [])[0]["status"] == "selected"
    assert not decider.requests


@pytest.mark.asyncio
async def test_t3_depth_with_its_own_switch_needs_no_seat_table(
    root: Path, decider: _Decider
) -> None:
    doc = _t3(root, "claude-opus-5-5")
    (root / "seats.json").write_text("{")
    depth = T3RecommendTask(task="t", access="read", review=ReviewBrief(numstat=_NUMSTAT))
    with pytest.raises(Exception, match="config_error"):
        await recommend_t3_seats([depth], doc, probe_instance=_available)
    assert not decider.requests
    _settings(root, auto_depth=True)
    payload = await recommend_t3_seats([depth], doc, probe_instance=_available)
    assert payload.get("results", [])[0]["status"] == "review_depth"
