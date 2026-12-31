from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
from fs_links import link_dir
from mcp.server.mcpserver.exceptions import ToolError

from agentnave import decision_engine, seat_recommendation
from agentnave.decision_model import (
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionRequest,
    Score,
    ScoreAnswer,
)
from agentnave.dispatch_prompt import READ_ONLY_ZH
from agentnave.host import Host
from agentnave.t3_cache import InstanceAvailability
from agentnave.t3_recommend import (
    T3_CHILD_IDENTITY_SUFFIX,
    T3_CHILD_ZH,
    T3_RECOMMEND_NEXT,
    T3_REMOTE_PEER_BOSS_NEXT,
    T3_REMOTE_PEER_BOSS_SUFFIX,
    T3_REMOTE_PEER_BOSS_ZH,
    T3_STAGED_NEXT,
    T3_STAGED_NOTE,
    T3_STAGED_READ_ONLY_INSTRUCTIONS,
    T3_STAGED_ZH,
    T3_WRITE_NEXT,
    T3RecommendTask,
    antigravity_delegate_next,
    normalize_t3_recommend_args,
    recommend_t3_seats,
)
from agentnave.t3_seats import T3SeatsFile


def _t3_doc() -> T3SeatsFile:
    return T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [
                {
                    "id": "w-easy",
                    "kind": "worker",
                    "role": "通用实现",
                    "description": "简单修改",
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": [{"instance": "i-1", "model": "m-1", "options": []}],
                },
                {
                    "id": "w-hard",
                    "kind": "worker",
                    "role": "通用实现",
                    "description": "复杂架构",
                    "access": "write",
                    "difficulty": "hard",
                    "candidates": [{"instance": "i-2", "model": "m-2", "options": []}],
                },
            ],
        }
    )


@pytest.mark.asyncio
async def test_t3_auto_leader_uses_highest_available_and_respects_named_seat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    doc = _t3_doc()
    doc.seats.append(
        doc.seats[0].model_copy(
            update={
                "id": "w-medium",
                "difficulty": "medium",
                "candidates": [
                    doc.seats[0]
                    .candidates[0]
                    .model_copy(update={"instance": "i-m", "model": "m-m"})
                ],
            }
        )
    )
    task = T3RecommendTask(task="lead", access="write", swarm_role="sub_boss")
    monkeypatch.setattr(
        decision_engine,
        "client_for_config",
        Mock(side_effect=AssertionError("unexpected decision")),
    )

    def probe_no_hard(instance: str, model: str) -> InstanceAvailability:
        if instance == "i-2":
            return InstanceAvailability(available=False, reason="quota exhausted", by="quota")
        return InstanceAvailability(available=True)

    payload = await recommend_t3_seats([task], doc, probe_instance=probe_no_hard)
    [result] = payload.get("results", [])
    assert result.get("seat") == "worker-medium"
    assert "medium" in result.get("note", "") and "hard" in result.get("note", "")
    [pick] = [
        json.loads(line)
        for path in (tmp_path / "seat-picks").glob("*.jsonl")
        for line in path.read_text().splitlines()
    ]
    assert pick["picked"] == "worker-medium" and pick["decider"] is None
    assert {seat["id"] for seat in pick["seats"]} == {"worker-easy", "worker-medium", "worker-hard"}

    # Medium unavailable -> falls back to hard without calling the decision model.
    def probe_no_medium(instance: str, model: str) -> InstanceAvailability:
        if instance == "i-m":
            return InstanceAvailability(available=False, reason="quota exhausted", by="quota")
        return InstanceAvailability(available=True)

    payload = await recommend_t3_seats([task], doc, probe_instance=probe_no_medium)
    [only_hard] = payload.get("results", [])
    assert only_hard.get("seat") == "worker-hard"
    assert "medium" in only_hard.get("note", "") and "hard" in only_hard.get("note", "")

    # Both medium and hard unavailable -> easy is excluded for auto sub_boss.
    def probe_only_easy(instance: str, model: str) -> InstanceAvailability:
        if instance in ("i-m", "i-2"):
            return InstanceAvailability(available=False, reason="quota exhausted", by="quota")
        return InstanceAvailability(available=True)

    payload = await recommend_t3_seats([task], doc, probe_instance=probe_only_easy)
    [blocked] = payload.get("results", [])
    assert blocked.get("status") == "unavailable" and "easy" in blocked.get("reason", "")

    # Both medium and hard available -> decision model grades complexity; named easy still allowed.
    class ComplexityDecider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            assert set(request.questions) == {"difficulty1", "difficulty2"}
            return {"difficulty1": ScoreAnswer(0), "difficulty2": ScoreAnswer(2)}

    monkeypatch.setattr(
        decision_engine, "client_for_config", Mock(return_value=ComplexityDecider())
    )
    payload = await recommend_t3_seats(
        [
            task.model_copy(update={"task": "small lead"}),
            task.model_copy(update={"task": "hard lead"}),
            task.model_copy(update={"seat": "worker-easy"}),
        ],
        doc,
        probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
    )
    small_auto, hard_auto, named = payload.get("results", [])
    assert small_auto.get("seat") == "worker-medium" and "note" not in small_auto
    assert hard_auto.get("seat") == "worker-hard" and "note" not in hard_auto
    assert named.get("seat") == "worker-easy" and "note" not in named


@pytest.mark.asyncio
async def test_t3_leader_checks_worker_group_before_availability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    doc = _t3_doc()
    explorer = doc.seats[0].model_copy(
        update={
            "id": "e",
            "kind": "explorer",
            "difficulty": "medium",
            "role": "探索",
            "access": "read",
        }
    )
    doc.seats.append(explorer)
    task = T3RecommendTask(task="inspect", access="read", swarm_role="sub_boss")
    named = task.model_copy(update={"seat": "explorer-medium"})
    monkeypatch.setattr(
        decision_engine,
        "client_for_config",
        Mock(side_effect=AssertionError("unexpected decision")),
    )

    def probe(instance: str, model: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    result = await recommend_t3_seats([task, named], doc, probe_instance=probe)
    lead, explicit = result.get("results", [])
    assert lead.get("seat") == "worker-hard"
    assert explicit.get("seat") == "explorer-medium" and "disabled" not in explicit.get("note", "")
    doc.seats[1].candidates.clear()
    result = await recommend_t3_seats([task], doc, probe_instance=probe)
    assert result.get("results", [])[0].get("status") == "unavailable"
    doc.seats = [explorer]
    result = await recommend_t3_seats([task], doc, probe_instance=probe)
    [fallback] = result.get("results", [])
    assert fallback.get("seat") == "explorer-medium" and "disabled" in fallback.get("note", "")

    # Even a single specialty must match when no general candidate is usable.
    empty_worker = explorer.model_copy(
        update={"id": "w", "kind": "worker", "access": "write", "candidates": []}
    )
    art = explorer.model_copy(update={"id": "art", "kind": "custom", "role": "art"})
    doc.seats = [explorer, empty_worker, art]

    class Decider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            assert set(request.questions) == {"role1", "role2"}
            return {"role1": ChoiceAnswer("none:no_match"), "role2": ChoiceAnswer("custom:art")}

    monkeypatch.setattr(decision_engine, "client_for_config", Mock(return_value=Decider()))
    result = await recommend_t3_seats(
        [task, task.model_copy(update={"task": "draw"})], doc, probe_instance=probe
    )
    blocked, matched = result.get("results", [])
    assert blocked.get("status") == "unavailable"
    assert matched.get("seat") == "art"


@pytest.mark.asyncio
async def test_t3_mixed_leader_direction_only_and_worker_grading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    doc = _t3_doc()
    doc.seats.append(
        doc.seats[0].model_copy(
            update={"id": "art", "kind": "custom", "role": "art", "difficulty": "medium"}
        )
    )

    class Decider:
        def evaluate(self, request: DecisionRequest) -> Answers:
            assert set(request.questions) == {"role1", "role2", "difficulty2", "role3"}
            assert isinstance(request.input, str) and "Judge difficulty" not in request.input
            return {
                "role1": ChoiceAnswer("general:worker"),
                "role2": ChoiceAnswer("general:worker"),
                "difficulty2": ScoreAnswer(0),
                "role3": ChoiceAnswer("custom:art"),
            }

    monkeypatch.setattr(decision_engine, "client_for_config", Mock(return_value=Decider()))
    payload = await recommend_t3_seats(
        [
            T3RecommendTask(task="lead", access="write", swarm_role="sub_boss"),
            T3RecommendTask(task="edit", access="write"),
            T3RecommendTask(task="art", access="read", may_implement=True, swarm_role="sub_boss"),
        ],
        doc,
        probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
    )
    lead, worker, art = payload.get("results", [])
    assert lead.get("seat") == "worker-hard"
    assert worker.get("seat") == "worker-easy"
    assert art.get("seat") == "art" and "medium" in art.get("note", "")
    assert "hard" in art.get("note", "")
    assert T3_STAGED_NOTE in art.get("note", "")


class _LocalSystemOne:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.reply: Callable[[], tuple[int, dict[str, Any]]] = lambda: (
            200,
            {"answers": {"difficulty": {"score": 2}}},
        )
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                headers = {k.lower(): v for k, v in self.headers.items()}
                owner.requests.append((self.path, headers, body))
                status, doc = owner.reply()
                raw = json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def systemone() -> Iterator[_LocalSystemOne]:
    srv = _LocalSystemOne()
    yield srv
    srv.server.shutdown()
    srv.server.server_close()


@pytest.mark.asyncio
async def test_claude_t3_always_loads_recommend_seat_when_config_is_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.client import Client

    from agentnave import mcp_runtime, t3
    from agentnave.host import Host
    from agentnave.mcp_server import mcp

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setattr(t3, "_cached_mode", "main")
    (tmp_path / "orchestration.json").write_text('{"version": 1, "preset": "split"}')
    (tmp_path / "t3-seats.json").write_text("{broken")

    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert tools["recommend_seat"].meta == {"anthropic/alwaysLoad": True}
        assert not (tools["start_agent"].meta or {}).get("anthropic/alwaysLoad")
        result = await client.call_tool("recommend_seat", {})
        assert result.is_error and "config_error:" in str(result.content)


@pytest.mark.asyncio
async def test_t3_recommend_custom_optional_key_and_broken_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, systemone: _LocalSystemOne
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    (tmp_path / "decision-model.json").write_text(
        json.dumps(
            {
                "version": 1,
                "decision_provider": "custom",
                "decision_model": "decider-v1",
                "decision_base_url": f"{systemone.base_url}/v1beta",
            }
        )
    )
    systemone.reply = lambda: (200, {"answers": {"difficulty": {"score": 0}}})

    # Missing decision-keys.json succeeds without Authorization.
    payload = await recommend_t3_seats(
        [T3RecommendTask(task="small edit", access="write")],
        _t3_doc(),
        probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
    )
    assert payload.get("results", [])[0].get("seat") == "worker-easy"
    assert systemone.requests[0][0] == "/v1beta/systemone"
    assert "authorization" not in systemone.requests[0][1]

    # Present custom key sends Bearer token.
    (tmp_path / "decision-keys.json").write_text(
        json.dumps({"version": 1, "keys": {"custom": "custom-secret"}})
    )
    await recommend_t3_seats(
        [T3RecommendTask(task="small edit", access="write")],
        _t3_doc(),
        probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
    )
    assert systemone.requests[1][1]["authorization"] == "Bearer custom-secret"

    # Corrupted decision-keys.json raises config_error even for custom.
    (tmp_path / "decision-keys.json").write_text("{broken")
    with pytest.raises(ToolError, match="config_error"):
        await recommend_t3_seats(
            [T3RecommendTask(task="small edit", access="write")],
            _t3_doc(),
            probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
        )

    # A removed source raises config_error naming it, never a fallback to gemini.
    (tmp_path / "decision-keys.json").write_text(
        json.dumps({"version": 1, "keys": {"gemini": "g-key"}})
    )
    (tmp_path / "decision-model.json").write_text(
        json.dumps({"version": 1, "decision_provider": "ollama", "decision_model": "m"})
    )
    with pytest.raises(ToolError, match="config_error.*removed"):
        await recommend_t3_seats(
            [T3RecommendTask(task="small edit", access="write")],
            _t3_doc(),
            probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
        )

    # Corrupted decision-model.json raises config_error instead of falling back to gemini.
    (tmp_path / "decision-model.json").write_text(
        json.dumps({"version": 1, "decision_provider": "custom", "decision_model": "m"})
    )
    with pytest.raises(ToolError, match="config_error"):
        await recommend_t3_seats(
            [T3RecommendTask(task="small edit", access="write")],
            _t3_doc(),
            probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
        )


@pytest.mark.asyncio
async def test_t3_recommend_passes_full_provider_config_for_cloud_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    seen: list[seat_recommendation.DecisionModelConfig] = []

    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            assert isinstance(request.input, str)
            assert isinstance(request.questions["difficulty"], Score)
            return {"difficulty": ScoreAnswer(0)}

    def _fake_client_for_config(
        config: seat_recommendation.DecisionModelConfig,
    ) -> _FakeClient:
        seen.append(config)
        return _FakeClient()

    monkeypatch.setattr(decision_engine, "client_for_config", _fake_client_for_config)
    for provider in ("openai", "typesafe", "openrouter"):
        (tmp_path / "decision-model.json").write_text(
            json.dumps({"version": 1, "decision_provider": provider})
        )
        payload = await recommend_t3_seats(
            [T3RecommendTask(task="small edit", access="write")],
            _t3_doc(),
            probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
        )
        assert payload.get("results", [])[0].get("seat") == "worker-easy"
    assert seen == [
        seat_recommendation.DecisionModelConfig("openai", "gpt-6-luna", None),
        seat_recommendation.DecisionModelConfig("typesafe", "jev-1.16.0", None),
        seat_recommendation.DecisionModelConfig("openrouter", "liquid/d1.3-ultra", None),
    ]
    # Each call announces itself before the model answers, then ends that line by its id.
    [day] = (tmp_path / "seat-picks").glob("*.jsonl")
    lines = [json.loads(text) for text in day.read_text(encoding="utf-8").splitlines()]
    assert [line["outcome"] for line in lines] == ["running", "picked"] * 3
    for running, picked in zip(lines[::2], lines[1::2], strict=True):
        assert running["id"] == picked["id"] and running["decider"] == picked["decider"]
        assert running["picked"] is None and picked["picked"] == "worker-easy"
        assert {seat["id"] for seat in running["seats"]} == {seat["id"] for seat in picked["seats"]}


@pytest.mark.asyncio
async def test_t3_batch_that_fails_on_one_answer_ends_every_started_pick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    (tmp_path / "decision-model.json").write_text(
        json.dumps({"version": 1, "decision_provider": "openai"})
    )

    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            first, *rest = request.questions
            answers: Answers = {first: ChoiceAnswer("no-such-seat")}
            answers.update({key: ScoreAnswer(0) for key in rest})
            return answers

    def _fake_client_for_config(_config: seat_recommendation.DecisionModelConfig) -> _FakeClient:
        return _FakeClient()

    monkeypatch.setattr(decision_engine, "client_for_config", _fake_client_for_config)
    with pytest.raises(ToolError, match="bad_response"):
        await recommend_t3_seats(
            [
                T3RecommendTask(task="small edit", access="write"),
                T3RecommendTask(task="another edit", access="write"),
            ],
            _t3_doc(),
            probe_instance=lambda _inst, _model: InstanceAvailability(available=True),
        )
    [day] = (tmp_path / "seat-picks").glob("*.jsonl")
    lines = [json.loads(text) for text in day.read_text(encoding="utf-8").splitlines()]
    started = {line["id"] for line in lines if line["outcome"] == "running"}
    ended = {line["id"] for line in lines if line["outcome"] == "failed"}
    assert len(started) == 2 and ended == started


@pytest.mark.asyncio
async def test_t3_staged_may_implement_validation_selection_and_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))

    doc = T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [
                {
                    "id": "r-easy",
                    "kind": "explorer",
                    "role": "探索",
                    "description": "只读排查",
                    "access": "read",
                    "difficulty": "easy",
                    "candidates": [{"instance": "i-r", "model": "m-r", "options": []}],
                },
                {
                    "id": "w-easy",
                    "kind": "worker",
                    "role": "通用实现",
                    "description": "简单修改",
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": [{"instance": "i-1", "model": "m-1", "options": []}],
                },
                {
                    "id": "w-hard",
                    "kind": "worker",
                    "role": "通用实现",
                    "description": "复杂架构",
                    "access": "write",
                    "difficulty": "hard",
                    "candidates": [{"instance": "i-2", "model": "m-2", "options": []}],
                },
                {
                    "id": "art",
                    "kind": "image",
                    "role": "插画",
                    "description": "生成插画",
                    "access": "write",
                    "candidates": [{"instance": "i-img", "model": "m-img", "options": []}],
                },
            ],
            "review": {
                "correctness-reviewer": [{"instance": "i-rev", "model": "m-rev", "options": []}]
            },
        }
    )

    def ok(_inst: str, _model: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    # Validation errors.
    with pytest.raises(ToolError, match="may_implement=true is only valid with access='read'"):
        await recommend_t3_seats(
            [T3RecommendTask(task="edit", access="write", may_implement=True)],
            doc,
            probe_instance=ok,
        )
    for staged_flag in (False, True):
        with pytest.raises(ToolError, match="Image generation seat"):
            await recommend_t3_seats(
                [
                    T3RecommendTask(
                        task="look", access="read", seat="art", may_implement=staged_flag
                    )
                ],
                doc,
                probe_instance=ok,
            )
    named = await recommend_t3_seats(
        [
            T3RecommendTask(task="look", access="read", seat="explorer-easy", may_implement=True),
            T3RecommendTask(task="edit", access="write", seat="explorer-easy"),
        ],
        doc,
        probe_instance=ok,
    )
    assert T3_STAGED_READ_ONLY_INSTRUCTIONS in named.get("results", [])[0].get("brief_suffix", "")
    assert named.get("results", [])[1].get("seat") == "explorer-easy"
    with pytest.raises(ToolError, match="cannot be used with may_implement=true"):
        await recommend_t3_seats(
            [
                T3RecommendTask(
                    task="look", access="read", seat="correctness-reviewer", may_implement=True
                )
            ],
            doc,
            probe_instance=ok,
        )
    with pytest.raises(ToolError, match="seat_required") as missing_exc:
        await recommend_t3_seats(
            [T3RecommendTask(task="investigate", access="read", may_implement=True)],
            doc,
            probe_instance=ok,
        )
    missing_msg = str(missing_exc.value)
    assert "worker-easy" in missing_msg and "worker-hard" in missing_msg
    assert "art" not in missing_msg and "explorer-easy" in missing_msg
    with pytest.raises(ToolError, match="picker=boss"):
        await recommend_t3_seats(
            [T3RecommendTask(task="investigate", access="read", seat="auto")],
            doc,
            probe_instance=ok,
        )

    # Legacy single-item normalization keeps may_implement and the chat id.
    assert normalize_t3_recommend_args(
        {"task": "check", "access": "read", "may_implement": True, "manager_session_id": "boss-1"}
    ) == {
        "tasks": [{"task": "check", "access": "read", "may_implement": True}],
        "manager_session_id": "boss-1",
    }

    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    # Decision picker auto-selection for may_implement=True excludes image seats and uses staged text.
    recorded: list[tuple[str, dict[str, str]]] = []

    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            assert isinstance(request.input, str)
            question = request.questions["role"]
            assert isinstance(question, Choice)
            recorded.append((request.input, dict(question.options)))
            return {"role": ChoiceAnswer("general:worker"), "difficulty": ScoreAnswer(2)}

    def _fake_client_for_config(_cfg: seat_recommendation.DecisionModelConfig) -> _FakeClient:
        return _FakeClient()

    monkeypatch.setattr(decision_engine, "client_for_config", _fake_client_for_config)
    staged_payload = await recommend_t3_seats(
        [T3RecommendTask(task="find root cause before fixing", access="read", may_implement=True)],
        doc,
        probe_instance=ok,
    )
    assert len(recorded) == 1
    assert "Implementation may follow" in recorded[0][0]
    assert set(recorded[0][1]) == {"general:explorer", "general:worker"}
    assert "art" not in recorded[0][1]
    staged_item = staged_payload.get("results", [])[0]
    assert staged_item.get("seat") == "worker-hard"
    assert staged_item.get("note") == T3_STAGED_NOTE
    assert staged_payload.get("brief_suffix") == (
        f"{T3_CHILD_IDENTITY_SUFFIX} {T3_STAGED_READ_ONLY_INSTRUCTIONS}"
    )
    assert "brief_suffix" not in staged_item
    assert T3_STAGED_NEXT in staged_payload["next"]
    assert T3_WRITE_NEXT in staged_payload["next"]

    localized = await recommend_t3_seats(
        [
            T3RecommendTask(
                task="查清问题后再修改", access="read", may_implement=True, seat="w-hard"
            ),
            T3RecommendTask(task="画一只猫", access="write", seat="art"),
        ],
        doc,
        probe_instance=ok,
    )
    staged_zh, art_zh = localized.get("results", [])
    staged_suffix = staged_zh.get("brief_suffix", "")
    assert "首轮只读" in staged_suffix and "父线程续接明确授权修改及范围" in staged_suffix
    assert "生图" not in staged_suffix
    art_suffix = art_zh.get("brief_suffix", "")
    assert (
        "原生生图子代理" in art_suffix and "真实扩展名" in art_suffix and "像素尺寸" in art_suffix
    )
    assert "不可用代码" in art_suffix and "首轮只读" not in art_suffix

    # Pure read-only omits T3_STAGED_NEXT and T3_WRITE_NEXT; pure write includes T3_WRITE_NEXT only.
    read_payload = await recommend_t3_seats(
        [T3RecommendTask(task="just inspect", access="read")],
        doc,
        probe_instance=ok,
    )
    assert T3_STAGED_NEXT not in read_payload["next"]
    assert T3_WRITE_NEXT not in read_payload["next"]

    write_payload = await recommend_t3_seats(
        [T3RecommendTask(task="apply fix", access="write")],
        doc,
        probe_instance=ok,
    )
    assert "插画: 生成插画 (image generation)" in recorded[-1][1]["image:art"]
    assert T3_STAGED_NEXT not in write_payload["next"]
    assert T3_WRITE_NEXT in write_payload["next"]
    assert "t3_worktree_handoff" in T3_WRITE_NEXT
    assert "t3_thread_read" in T3_WRITE_NEXT
    assert "--force" in T3_WRITE_NEXT


def test_t3_next_switches_candidates_on_quota_failure_but_not_when_state_is_unclear() -> None:
    rejected, quota = T3_RECOMMEND_NEXT.split("(2)")
    assert "creates no task" in rejected and "same clientRequestId" in rejected
    assert "explicit quota or usage limit" in quota
    assert "new clientRequestId" in quota and "worktree is clean" in quota
    assert "or the blockage" in quota
    assert "orchestrator_capabilities" not in T3_RECOMMEND_NEXT


@pytest.mark.asyncio
async def test_t3_remote_peer_boss_skips_local_seats_decision_and_validates_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uuid

    from mcp.client import Client

    from agentnave import mcp_runtime, t3
    from agentnave.dispatch_prompt import READ_ONLY_INSTRUCTIONS, READ_ONLY_ZH
    from agentnave.host import Host
    from agentnave.mcp_server import mcp

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))

    def fail_probe(_inst: str, _model: str) -> InstanceAvailability:
        raise AssertionError("remote=True must not probe local instances")

    def fail_models(_inst: str) -> Any:
        raise AssertionError("remote=True must not read local instance model caches")

    def fail_decision(_cfg: Any) -> Any:
        raise AssertionError("remote=True must not invoke the local decision model")

    monkeypatch.setattr(decision_engine, "client_for_config", fail_decision)

    # Works identically under picker=boss and picker=decision without touching local seats.
    for picker in ("boss", "decision"):
        (tmp_path / "seats.json").write_text(json.dumps({"version": 1, "picker": picker}))
        res = await recommend_t3_seats(
            [
                T3RecommendTask(task="在 Windows 上跑定向测试", access="read", remote=True),
                T3RecommendTask(task="Fix remote installer script", access="write", remote=True),
                T3RecommendTask(
                    task="先排查远端构建再决定是否修改",
                    access="read",
                    remote=True,
                    may_implement=True,
                ),
            ],
            _t3_doc(),
            probe_instance=fail_probe,
            read_models=fail_models,
        )
        items = res.get("results", [])
        assert len(items) == 3
        zh_read, en_write, zh_staged = items
        for item in items:
            assert item["status"] == "selected"
            assert "candidates" not in item
            assert "seat" not in item
            assert "role" not in item
            assert "start_bot" not in item
            uuid.UUID(item.get("clientRequestId", ""))
        assert zh_read.get("brief_suffix") == f"{T3_REMOTE_PEER_BOSS_ZH} {READ_ONLY_ZH}"
        assert en_write.get("brief_suffix") == T3_REMOTE_PEER_BOSS_SUFFIX
        assert zh_staged.get("brief_suffix") == f"{T3_REMOTE_PEER_BOSS_ZH} {T3_STAGED_ZH}"
        assert "orchestrator_capabilities(environmentId)" in res["next"]
        assert (
            'For remote writes or tasks needing isolation, pass isolation="worktree" as needed.'
        ) in res["next"]
        assert "Do not pass" not in res["next"]
        assert "unsupported" not in res["next"]
        assert (
            "starts from the target environment's default branch and "
            "cannot see unpushed local commits"
        ) in res["next"]
        assert (
            "If an older peer rejects cross-machine worktree isolation, stop and report the "
            "blockage; never fall back to writing in the shared directory."
        ) in res["next"]
        assert "For may_implement=true, pass it on the first delegate_task" in res["next"]
        assert 'do not use interactionMode: "plan"' in res["next"]
        assert (
            "Local rules on switching candidates and shared mode do not apply to remote items."
        ) in res["next"]
        assert res["next"] == T3_REMOTE_PEER_BOSS_NEXT
        assert T3_RECOMMEND_NEXT not in res["next"]
        assert T3_STAGED_NEXT not in res["next"]
        assert T3_WRITE_NEXT not in res["next"]

    # Remote-only calls must not write bogus unavailable rows into seat-picks.
    assert not list((tmp_path / "seat-picks").glob("*.jsonl"))

    # English read-only remote task appends English READ_ONLY_INSTRUCTIONS.
    en_read = await recommend_t3_seats(
        [T3RecommendTask(task="Run targeted tests on remote host", access="read", remote=True)],
        _t3_doc(),
        probe_instance=fail_probe,
        read_models=fail_models,
    )
    assert en_read.get("brief_suffix") == (f"{T3_REMOTE_PEER_BOSS_SUFFIX} {READ_ONLY_INSTRUCTIONS}")
    assert "brief_suffix" not in en_read.get("results", [])[0]

    # Reject local seat, review slot, auto, bot, and both swarm_role values with remote=True.
    for bad_task, match in (
        (T3RecommendTask(task="x", access="write", remote=True, seat="worker-easy"), "remote=true"),
        (T3RecommendTask(task="x", access="read", remote=True, seat="review-main"), "remote=true"),
        (T3RecommendTask(task="x", access="write", remote=True, seat="auto"), "remote=true"),
        (T3RecommendTask(task="x", access="write", remote=True, bot="video"), "remote"),
        (
            T3RecommendTask(task="x", access="write", remote=True, swarm_role="sub_boss"),
            "omit swarm_role",
        ),
        (
            T3RecommendTask(task="x", access="write", remote=True, swarm_role="worker"),
            "omit swarm_role",
        ),
    ):
        with pytest.raises(ToolError, match=match):
            await recommend_t3_seats(
                [bad_task], _t3_doc(), probe_instance=fail_probe, read_models=fail_models
            )

    # Mixed local + remote batch returns local candidates for local item and peer-boss for remote.
    (tmp_path / "seats.json").write_text(json.dumps({"version": 1, "picker": "boss"}))
    mixed = await recommend_t3_seats(
        [
            T3RecommendTask(task="local edit", access="write", seat="worker-easy"),
            T3RecommendTask(task="remote check", access="read", remote=True),
        ],
        _t3_doc(),
        probe_instance=lambda _i, _m: InstanceAvailability(available=True),
        read_models=lambda _i: None,
    )
    local_item, remote_item = mixed.get("results", [])
    assert "candidates" in local_item and local_item.get("seat") == "worker-easy"
    assert "candidates" not in remote_item and "seat" not in remote_item
    assert T3_RECOMMEND_NEXT in mixed["next"]
    assert T3_WRITE_NEXT in mixed["next"]
    assert T3_REMOTE_PEER_BOSS_NEXT in mixed["next"]

    # Antigravity host still receives its delegate_task bridge hint on remote-only batches.
    (tmp_path / "orchestration.json").write_text('{"version": 1, "preset": "split"}')
    doc = _t3_doc().model_copy(update={"bosses": ["antigravity"]})
    (tmp_path / "t3-seats.json").write_text(doc.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(mcp_runtime, "HOST", Host("antigravity", "env"))
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-agy")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        raw = await client.call_tool(
            "recommend_seat",
            {"tasks": [{"task": "remote verify", "access": "read", "remote": True}]},
        )
        assert not raw.is_error
        structured = raw.structured_content
        assert structured is not None
        payload = structured.get("result", structured)
        assert T3_REMOTE_PEER_BOSS_NEXT in payload["next"]
        assert "call delegate_task directly" in payload["next"]


def test_non_t3_staged_usable_excludes_image_seats() -> None:
    from agentnave.orchestration_roles import CustomSeatStatus

    worker = CustomSeatStatus(
        id="worker-easy",
        kind="worker",
        role="通用实现",
        description="改代码",
        access="write",
        difficulty="easy",
        provider="claude",
        model="sonnet",
    )
    image = CustomSeatStatus(
        id="image-generator",
        kind="image",
        role="插画",
        description="生成插画",
        access="write",
        provider="codex",
        model="gpt",
    )
    catalog_both = seat_recommendation._Catalog(  # pyright: ignore[reportPrivateUsage]
        seat_recommendation.DecisionModelConfig(), {"worker": worker, "art": image}
    )
    usable_staged = seat_recommendation._usable(  # pyright: ignore[reportPrivateUsage]
        catalog_both, "read", staged=True
    )
    assert isinstance(usable_staged, dict) and set(usable_staged) == {"worker"}
    usable_write = seat_recommendation._usable(  # pyright: ignore[reportPrivateUsage]
        catalog_both, "write", staged=False
    )
    assert isinstance(usable_write, dict) and set(usable_write) == {"worker", "art"}

    catalog_image_only = seat_recommendation._Catalog(  # pyright: ignore[reportPrivateUsage]
        seat_recommendation.DecisionModelConfig(), {"art": image}
    )
    err = seat_recommendation._usable(  # pyright: ignore[reportPrivateUsage]
        catalog_image_only, "read", staged=True
    )
    assert isinstance(err, seat_recommendation.RecommendationError)
    assert err.code == "no_candidates"


def test_antigravity_delegate_next_is_conditional_and_platform_specific() -> None:
    for posix in ("darwin", "linux"):
        text = antigravity_delegate_next(posix)
        assert "call delegate_task directly" in text
        assert "clientRequestId" in text
        assert "acp-mcp-call delegate_task - <<'T3_JSON'" in text
        assert "- < payload.json" in text
        assert "T3_ACP_MCP_CALL" not in text
        assert "PowerShell" not in text

    win = antigravity_delegate_next("win32")
    assert "call delegate_task directly" in win
    assert "clientRequestId" in win
    assert "| & $env:T3_ACP_MCP_CALL delegate_task -" in win
    assert "\\uXXXX" in win
    assert "ELECTRON_RUN_AS_NODE" not in win
    assert "<<'T3_JSON'" not in win


@pytest.mark.asyncio
async def test_t3_review_slots_inheritance_no_fallback_unconfigured_and_legacy_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave.t3_recommend import catalog_t3_seats

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    doc = T3SeatsFile.model_validate({"version": 1, "enabled": True, "seats": [], "review": {}})

    def ok(_inst: str, _model: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    # 1. Completely unconfigured -> catalog reports all 3 as unavailable with not_configured; dispatch raises not_configured.
    empty_cat = catalog_t3_seats(doc, mode="split", probe_instance=ok)
    rev_cat = empty_cat.get("review", [])
    assert [item if isinstance(item, str) else item.slot for item in rev_cat] == [
        "review-main",
        "review-quick",
        "review-verify",
    ]
    assert all(
        not isinstance(item, str) and item.available is False and "not_configured" in item.reason
        for item in rev_cat
    )
    for slot in ("review-main", "review-quick", "review-verify"):
        with pytest.raises(ToolError, match="not_configured"):
            await recommend_t3_seats(
                [T3RecommendTask(task="review", access="read", seat=slot)],
                doc,
                probe_instance=ok,
            )

    # 2. review-slots.json configures review-main; review-quick (empty []) and review-verify (omitted)
    #    explicitly inherit review-main with clear notes (fresh thread semantics for review-verify).
    (tmp_path / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "t3": {
                    "review-main": [{"instance": "inst-main", "model": "m-main", "options": []}],
                    "review-quick": [],
                },
            }
        )
    )
    inh_cat = catalog_t3_seats(doc, mode="split", probe_instance=ok).get("review", [])
    assert inh_cat == ["review-main", "review-quick", "review-verify"]
    inh_res = await recommend_t3_seats(
        [
            T3RecommendTask(task="quick pass", access="read", seat="review-quick"),
            T3RecommendTask(task="verify pass", access="read", seat="review-verify"),
            T3RecommendTask(task="legacy sec", access="read", seat="security-reviewer"),
        ],
        doc,
        probe_instance=ok,
    )
    r_quick, r_verify, r_legacy = inh_res.get("results", [])
    assert r_quick["status"] == "selected" and r_quick.get("seat") == "review-quick"
    assert "inherited review-main" in r_quick.get("note", "")
    assert r_verify["status"] == "selected" and r_verify.get("seat") == "review-verify"
    assert "inherited review-main" in r_verify.get("note", "")
    assert "fresh independent thread" in r_verify.get("note", "")
    assert r_legacy["status"] == "selected" and r_legacy.get("seat") == "review-verify"
    assert "Deprecated review role" in r_legacy.get("note", "")

    # 3. Explicitly configured review-quick/review-verify whose candidates are all unavailable
    #    MUST NOT fall back to review-main!
    reset_at = datetime.now(UTC) + timedelta(minutes=30)
    (tmp_path / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "t3": {
                    "review-main": [{"instance": "inst-main", "model": "m-main", "options": []}],
                    "review-quick": [{"instance": "inst-dead", "model": "m-dead", "options": []}],
                    "review-verify": [{"instance": "inst-dead", "model": "m-dead", "options": []}],
                },
            }
        )
    )

    def probe_dead_quick(inst: str, _model: str) -> InstanceAvailability:
        if inst == "inst-dead":
            return InstanceAvailability(available=False, reason="cooldown", resets_at=reset_at)
        return InstanceAvailability(available=True)

    no_fb = await recommend_t3_seats(
        [
            T3RecommendTask(task="quick", access="read", seat="review-quick"),
            T3RecommendTask(task="verify", access="read", seat="review-verify"),
        ],
        doc,
        probe_instance=probe_dead_quick,
    )
    for item, expected_seat in zip(
        no_fb.get("results", []), ("review-quick", "review-verify"), strict=True
    ):
        assert item["status"] == "unavailable"
        assert item.get("seat") == expected_seat
        assert "no fallback to 'review-main'" in item.get("reason", "")
        assert item.get("earliest_reset_at") is not None

    # 4. Corrupt review-slots.json must not block valid T3 task seats or catalog;
    #    explicit review slot requests still raise config_error.
    task_doc = T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [
                {
                    "id": "w1",
                    "kind": "worker",
                    "role": "通用执行",
                    "description": "写代码",
                    "access": "write",
                    "difficulty": "medium",
                    "candidates": [{"instance": "inst-main", "model": "m-main", "options": []}],
                }
            ],
            "review": {},
        }
    )
    (tmp_path / "review-slots.json").write_text("{broken")
    cat = catalog_t3_seats(task_doc, mode="split", probe_instance=ok)
    assert any("worker-medium" in (entry.seats or {}).values() for entry in cat.get("seats", []))
    assert "review" not in cat
    assert "review-slots.json" in cat.get("review_error", "")
    task_res = await recommend_t3_seats(
        [T3RecommendTask(task="edit file", access="write", seat="w1")],
        task_doc,
        probe_instance=ok,
    )
    assert task_res.get("results", [])[0]["status"] == "selected"
    with pytest.raises(ToolError, match="config_error"):
        await recommend_t3_seats(
            [T3RecommendTask(task="review", access="read", seat="review-main")],
            task_doc,
            probe_instance=ok,
        )


@pytest.mark.asyncio
async def test_t3_target_takes_the_spelling_the_codex_instance_lists(tmp_path: Path) -> None:
    """A Codex model saved as `X` or `codex/X` goes out as the instance's cache spells it."""
    caches = tmp_path / "caches"
    caches.mkdir()

    def cache(instance: str, driver: str, slugs: list[str]) -> None:
        models = [{"slug": slug, "name": "private-ignored"} for slug in slugs]
        (caches / f"{instance}.json").write_text(json.dumps({"driver": driver, "models": models}))

    cache("magpie", "codex", ["codex/gpt-6.2-sol", "trae-cn/deepseek-v4"])
    cache("own", "codex", ["gpt-6.2-sol"])
    cache("both", "codex", ["gpt-6.2-sol", "codex/gpt-6.2-sol"])
    cache("other", "claudeAgent", ["codex/m"])
    (caches / "broken.json").write_text("{broken")
    seats = [
        ("magpie", "gpt-6.2-sol", "codex/gpt-6.2-sol"),
        ("own", "codex/gpt-6.2-sol", "gpt-6.2-sol"),
        ("both", "gpt-6.2-sol", "gpt-6.2-sol"),
        # Another route is a different model; another driver takes one spelling.
        ("magpie", "deepseek-v4", "deepseek-v4"),
        ("magpie", "codex/trae-cn/deepseek-v4", "codex/trae-cn/deepseek-v4"),
        ("other", "m", "m"),
        # Without a readable list the saved name goes as is.
        ("broken", "gpt-6.2-sol", "gpt-6.2-sol"),
        ("missing", "codex/gpt-6.2-sol", "codex/gpt-6.2-sol"),
    ]
    from agentnave.t3_cache import instance_models

    probed: list[tuple[str, str]] = []

    def probe(instance: str, model: str) -> InstanceAvailability:
        probed.append((instance, model))
        return InstanceAvailability(available=True)

    for instance, saved, expected in seats:
        doc = T3SeatsFile.model_validate(
            {
                "version": 1,
                "enabled": True,
                "seats": [
                    {
                        "id": "w-easy",
                        "kind": "worker",
                        "role": "通用实现",
                        "description": "简单修改",
                        "access": "write",
                        "difficulty": "easy",
                        "candidates": [{"instance": instance, "model": saved, "options": []}],
                    }
                ],
            }
        )
        payload = await recommend_t3_seats(
            [T3RecommendTask(task="edit", access="write", seat="w-easy")],
            doc,
            probe_instance=probe,
            read_models=lambda name: instance_models(name, home=tmp_path),
        )
        [result] = payload.get("results", [])
        [candidate] = result.get("candidates", [])
        assert candidate["target"]["model"] == expected, (instance, saved)
        # Quota windows are checked under the same spelling T3 receives.
        assert probed.pop() == (instance, expected)


@pytest.mark.asyncio
async def test_t3_candidates_follow_the_tray_snapshot_only_when_t3_allows_and_the_account_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from datetime import UTC, datetime, timedelta

    from agentnave import provider_health
    from agentnave.t3_cache import probe_for

    now = datetime.now(UTC)
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    home = tmp_path / "t3"
    (home / "caches").mkdir(parents=True)
    (home / "userdata").mkdir()
    account_dir = tmp_path / "claude-work"
    other_dir = tmp_path / "claude-other"

    def cache(instance: str, driver: str, **extra: object) -> None:
        document = {"instanceId": instance, "driver": driver, **extra}
        (home / "caches" / f"{instance}.json").write_text(json.dumps(document))

    cache("codex", "codex")
    cache("work", "claudeAgent")
    cache("stranger", "claudeAgent")
    cache("broken-codex", "codex", status="error")
    instances = {
        "codex": {"driver": "codex"},
        "work": {"driver": "claudeAgent", "config": {"homePath": str(account_dir)}},
        "stranger": {"driver": "claudeAgent", "config": {"homePath": str(other_dir)}},
        "broken-codex": {"driver": "codex"},
    }
    (home / "userdata" / "settings.json").write_text(json.dumps({"providerInstances": instances}))
    named = {"id": "work", "provider": "claude", "label": "W", "dir": str(account_dir)}
    (root / "accounts.json").write_text(
        json.dumps({"version": 1, "accounts": [{**named, "managed": False}]})
    )
    later = int((now + timedelta(days=2)).timestamp() * 1000)
    window = {"minutes": 10080, "model": None, "used_percent": 100, "resets_at": later}

    def spent(provider: str, account: str | None) -> dict[str, object]:
        groups = [{"name": None, "windows": [window]}]
        checked = int(now.timestamp() * 1000) - 1000
        return {"provider": provider, "account": account, "checked_at": checked, "groups": groups}

    snapshot = {"version": 1, "accounts": [spent("codex", None), spent("claude", "work")]}
    (root / "quota.json").write_text(json.dumps(snapshot))

    probe = probe_for(home, now=now)
    # The default instance spends the CLI's default account, a custom one the account whose
    # directory it names; an instance whose home matches no account is not checked.
    assert probe("codex", "gpt-5.5").by == "quota"
    work = probe("work", "claude-opus-4-6")
    assert work.by == "quota" and work.reason is not None and "weekly" in work.reason
    assert work.resets_at is not None
    assert probe("stranger", "claude-opus-4-6").available is True
    # What T3's cache rules out stays T3's verdict.
    broken = probe("broken-codex", "gpt-5.5")
    assert broken.by == "t3" and broken.reason == "instance status is error"
    # A user freeze of the CLI also stops the instance whose account is unknown; one account's
    # freeze only the instance known to run as it.
    until = now + timedelta(hours=3)
    provider_health.freeze(root, "claude", until)
    stopped = probe("stranger", "claude-opus-4-6")
    assert stopped.by == "frozen" and stopped.resets_at == until
    assert "frozen by the user" in str(stopped.reason)
    provider_health.unfreeze(root, "claude")
    provider_health.freeze(root, "claude", until, account="work")
    assert probe("work", "claude-opus-4-6").by == "frozen"
    assert probe("stranger", "claude-opus-4-6").available is True
    provider_health.unfreeze(root, "claude", account="work")

    doc = T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [
                {
                    "id": "w-easy",
                    "kind": "worker",
                    "role": "通用实现",
                    "description": "简单修改",
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": [
                        {"instance": "work", "model": "claude-opus-4-6", "options": []},
                        {
                            "instance": "stranger",
                            "model": "claude-opus-4-6",
                            "options": [{"id": "effort", "value": "high"}],
                        },
                    ],
                }
            ],
        }
    )
    payload = await recommend_t3_seats(
        [T3RecommendTask(task="改  一下\n设置页", access="write", seat="w-easy")],
        doc,
        probe_instance=probe,
        read_models=lambda name: None,
        host_obj=Host(name="claude", source="env"),
    )
    [result] = payload.get("results", [])
    assert [c["target"]["providerInstanceId"] for c in result.get("candidates", [])] == ["stranger"]
    [line] = [
        json.loads(text)
        for path in (root / "seat-picks").glob("*.jsonl")
        for text in path.read_text(encoding="utf-8").splitlines()
    ]
    assert {k: line[k] for k in ("mode", "host", "task", "outcome", "picked", "decider")} == {
        "mode": "t3",
        "host": "claude",
        "task": "改 一下 设置页",
        "outcome": "picked",
        "picked": "worker-easy",
        "decider": None,
    }
    [seat] = line["seats"]
    assert seat["probability"] is None
    skipped, first = seat["candidates"]
    assert first["instance"] == "stranger" and first["status"] == "first"
    assert first["effort"] == "high"
    assert skipped["instance"] == "work" and skipped["status"] == "skipped"
    assert skipped["by"] == "quota" and skipped["resets_at"] == later


def test_t3_instance_with_its_own_home_maps_by_directory_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from datetime import UTC, datetime, timedelta

    from agentnave.t3_cache import probe_for

    now = datetime.now(UTC)
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    root.mkdir(parents=True, exist_ok=True)
    home = tmp_path / "t3"
    (home / "caches").mkdir(parents=True)
    (home / "userdata").mkdir()
    default_dir, work_dir = tmp_path / "claude-default", tmp_path / "claude-work"
    default_dir.mkdir()
    work_dir.mkdir()
    # The home is compared as a real path, so a link to the account's folder is that account.
    link_dir(tmp_path / "link-to-work", work_dir)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(default_dir))
    (home / "caches" / "claudeAgent.json").write_text(
        json.dumps({"instanceId": "claudeAgent", "driver": "claudeAgent"})
    )
    account = {"id": "work", "provider": "claude", "label": "W", "dir": str(work_dir)}
    (root / "accounts.json").write_text(
        json.dumps({"version": 1, "accounts": [{**account, "managed": False}]})
    )
    later = int((now + timedelta(days=2)).timestamp() * 1000)
    window = {"minutes": 10080, "model": None, "used_percent": 100, "resets_at": later}
    checked = int(now.timestamp() * 1000) - 1000
    # Only the named account is spent.
    (root / "quota.json").write_text(
        json.dumps(
            {
                "version": 1,
                "accounts": [
                    {
                        "provider": "claude",
                        "account": "work",
                        "checked_at": checked,
                        "groups": [{"name": None, "windows": [window]}],
                    }
                ],
            }
        )
    )

    def probe(path: Path | None) -> InstanceAvailability:
        config = {"homePath": str(path)} if path is not None else {}
        instances = {"claudeAgent": {"driver": "claudeAgent", "config": config}}
        (home / "userdata" / "settings.json").write_text(
            json.dumps({"providerInstances": instances})
        )
        return probe_for(home, now=now)("claudeAgent", "claude-opus-4-6")

    # The default instance pointed at the named account's folder spends that account.
    assert probe(tmp_path / "link-to-work").by == "quota"
    # Pointed at the default folder, or without a home of its own, it is the default account.
    assert probe(default_dir).available is True
    assert probe(None).available is True
    # Pointed elsewhere it matches no account and is not checked, even when the default is spent.
    (root / "quota.json").write_text(
        (root / "quota.json").read_text().replace('"account": "work"', '"account": null')
    )
    assert probe(None).by == "quota"
    assert probe(tmp_path / "elsewhere").available is True


@pytest.mark.asyncio
async def test_t3_record_keeps_configured_order_and_blocked_seats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"decision"}')
    import os

    doc = T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [
                {
                    "id": "w-easy",
                    "kind": "worker",
                    "role": "通用实现",
                    "description": "简单修改",
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": [{"instance": "spent", "model": "m-1", "options": []}],
                },
                {
                    "id": "w-hard",
                    "kind": "worker",
                    "role": "通用实现",
                    "description": "复杂架构",
                    "access": "write",
                    "difficulty": "hard",
                    "candidates": [
                        {"instance": "spent", "model": "m-2", "options": []},
                        {"instance": "ok", "model": "m-2", "options": []},
                    ],
                },
            ],
        }
    )

    def probe(instance: str, model: str) -> InstanceAvailability:
        if instance == "spent":
            return InstanceAvailability(available=False, reason="quota exhausted", by="quota")
        return InstanceAvailability(available=True)

    payload = await recommend_t3_seats(
        [T3RecommendTask(task="edit", access="write")],
        doc,
        probe_instance=probe,
        read_models=lambda name: None,
    )
    [result] = payload.get("results", [])
    assert result.get("seat") == "worker-hard"
    root = Path(os.environ["AGENTNAVE_DATA_DIR"])
    [line] = [
        json.loads(text)
        for path in (root / "seat-picks").glob("*.jsonl")
        for text in path.read_text(encoding="utf-8").splitlines()
    ]
    seats = {seat["id"]: seat for seat in line["seats"]}
    assert {seat["kind"] for seat in line["seats"]} == {"worker"}
    # The seat whose every candidate is blocked is still recorded, with why.
    assert [(c["instance"], c["status"], c["by"]) for c in seats["worker-easy"]["candidates"]] == [
        ("spent", "skipped", "quota")
    ]
    # Candidates stay in their configured order; the first usable one is first.
    assert [(c["instance"], c["status"]) for c in seats["worker-hard"]["candidates"]] == [
        ("spent", "skipped"),
        ("ok", "first"),
    ]


def test_slim_t3_catalog_grouping_boundaries_availability_child_and_pickers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from agentnave.t3_recommend import (
        T3_CATALOG_NEXT,
        T3_CHILD_CATALOG_NEXT,
        catalog_t3_seats,
    )

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    reset_at = datetime(2026, 12, 26, 8, 0, 0, tzinfo=UTC)
    later_reset = reset_at + timedelta(hours=2)
    doc = T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [
                {
                    "id": "w-easy",
                    "kind": "worker",
                    "role": "通用执行",
                    "description": "通用执行",  # same as role -> omitted
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": [
                        {
                            "instance": "inst-ok",
                            "model": "m-fast",
                            "options": [{"id": "effort", "value": "low"}],
                        }
                    ],
                },
                {
                    "id": "w-hard",
                    "kind": "worker",
                    "role": "通用执行",
                    "description": "通用执行",
                    "access": "write",
                    "difficulty": "hard",
                    "candidates": [
                        {"instance": "inst-dead-1", "model": "m-1", "options": []},
                        {"instance": "inst-dead-2", "model": "m-2", "options": []},
                    ],
                },
                # Same role name across custom seats, but different description or access: must NOT merge.
                {
                    "id": "spec-a-easy",
                    "kind": "custom",
                    "role": "专项",
                    "description": "前端页面",
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": [{"instance": "inst-ok", "model": "m-ui", "options": []}],
                },
                {
                    "id": "spec-b-medium",
                    "kind": "custom",
                    "role": "专项",
                    "description": "后端接口",
                    "access": "write",
                    "difficulty": "medium",
                    "candidates": [{"instance": "inst-ok", "model": "m-be", "options": []}],
                },
                {
                    "id": "spec-c-hard",
                    "kind": "custom",
                    "role": "专项",
                    "description": "前端页面",
                    "access": "read",
                    "difficulty": "hard",
                    "candidates": [{"instance": "inst-ok", "model": "m-ro", "options": []}],
                },
                # Same role/description/access as worker, but kind='custom': must NOT merge into worker.
                {
                    "id": "custom-worker-medium",
                    "kind": "custom",
                    "role": "通用执行",
                    "description": "通用执行",
                    "access": "write",
                    "difficulty": "medium",
                    "candidates": [{"instance": "inst-ok", "model": "m-cw", "options": []}],
                },
                {
                    "id": "image-generator",
                    "kind": "image",
                    "role": "生图",
                    "description": "生成海报",
                    "access": "write",
                    "candidates": [{"instance": "inst-dead-1", "model": "m-img", "options": []}],
                },
            ],
            "review": {},
        }
    )
    (tmp_path / "review-slots.json").write_text(
        json.dumps(
            {
                "version": 1,
                "t3": {
                    "review-main": [{"instance": "inst-ok", "model": "m-rev", "options": []}],
                    "review-quick": [],
                    "review-verify": [{"instance": "inst-dead-1", "model": "m-v", "options": []}],
                },
            }
        ),
        encoding="utf-8",
    )

    def probe(inst: str, _model: str) -> InstanceAvailability:
        if inst == "inst-dead-1":
            return InstanceAvailability(
                available=False, reason="quota exhausted", resets_at=reset_at
            )
        if inst == "inst-dead-2":
            return InstanceAvailability(
                available=False, reason="rate limited", resets_at=later_reset
            )
        return InstanceAvailability(available=True)

    for picker in ("boss", "decision"):
        (tmp_path / "seats.json").write_text(
            json.dumps({"version": 1, "picker": picker}), encoding="utf-8"
        )
        cat = catalog_t3_seats(doc, mode="split", probe_instance=probe, child=False)
        assert cat.get("picker") == picker
        assert cat["next"] == T3_CATALOG_NEXT
        entries = cat.get("seats", [])
        # 6 distinct entries: 1 worker group, 4 non-merged custom groups (diff desc/access/kind), 1 image seat.
        assert len(entries) == 6
        worker_entry = entries[0]
        assert worker_entry.role == "通用执行" and worker_entry.description is None
        assert worker_entry.seats == {"easy": "worker-easy", "hard": "worker-hard"}
        assert worker_entry.unavailable is not None
        assert set(worker_entry.unavailable) == {"hard"}
        assert "quota exhausted" in worker_entry.unavailable["hard"].reason
        assert worker_entry.unavailable["hard"].resets_at == "2026-12-26T08:00:00Z"
        # Same-name custom seats with distinct description, access, or kind stay separate.
        custom_entries = entries[1:5]
        assert [(e.role, e.description, e.access, e.seats) for e in custom_entries] == [
            ("专项", "前端页面", "write", {"easy": "spec-a-easy"}),
            ("专项", "后端接口", "write", {"medium": "spec-b-medium"}),
            ("专项", "前端页面", "read", {"hard": "spec-c-hard"}),
            ("通用执行", None, "write", {"medium": "custom-worker-medium"}),
        ]
        assert all(e.unavailable is None for e in custom_entries)
        # Image seat has kind="image", seat=<id>, no difficulty map, and unavailable details.
        img_entry = entries[5]
        assert img_entry.kind == "image" and img_entry.seat == "image-generator"
        assert img_entry.seats is None and img_entry.available is False
        assert img_entry.resets_at == "2026-12-26T08:00:00Z"
        # Review slots: available ones are plain names; unavailable has slot, reason, resets_at.
        rev = cat.get("review", [])
        assert rev[0] == "review-main" and rev[1] == "review-quick"
        assert not isinstance(rev[2], str)
        assert rev[2].slot == "review-verify" and rev[2].available is False
        assert rev[2].resets_at == "2026-12-26T08:00:00Z"

    # child=True omits image seat and uses child catalog next.
    child_cat = catalog_t3_seats(doc, mode="split", probe_instance=probe, child=True)
    assert child_cat["next"] == T3_CHILD_CATALOG_NEXT
    child_seats = child_cat.get("seats", [])
    assert all(e.kind != "image" for e in child_seats)
    assert len(child_seats) == 5


@pytest.mark.asyncio
async def test_slim_t3_recommend_shared_vs_mixed_brief_suffix_and_object_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "seats.json").write_text('{"version":1,"picker":"boss"}', encoding="utf-8")
    doc = T3SeatsFile.model_validate(
        {
            "version": 1,
            "enabled": True,
            "seats": [
                {
                    "id": "w-easy",
                    "kind": "worker",
                    "role": "通用执行",
                    "description": "写代码",
                    "access": "write",
                    "difficulty": "easy",
                    "candidates": [
                        {
                            "instance": "inst-1",
                            "model": "m-1",
                            "options": [{"id": "effort", "value": "low"}],
                        },
                        {"instance": "inst-2", "model": "m-2", "options": []},
                    ],
                },
                {
                    "id": "img-1",
                    "kind": "image",
                    "role": "生图",
                    "description": "画图",
                    "access": "write",
                    "candidates": [{"instance": "inst-1", "model": "m-img", "options": []}],
                },
            ],
            "review": {},
        }
    )

    def ok(_i: str, _m: str) -> InstanceAvailability:
        return InstanceAvailability(available=True)

    # 1. Identical brief_suffix across multiple items -> hoisted once to top-level brief_suffix.
    same = await recommend_t3_seats(
        [
            T3RecommendTask(task="实现模块 A", access="write", seat="worker-easy"),
            T3RecommendTask(task="实现模块 B", access="write", seat="worker-easy"),
        ],
        doc,
        probe_instance=ok,
        read_models=lambda _: None,
    )
    same_results = same.get("results", [])
    assert same.get("brief_suffix") == T3_CHILD_ZH
    assert all("brief_suffix" not in item for item in same_results)
    assert same_results[0].get("candidates") == [
        {"target": {"providerInstanceId": "inst-1", "model": "m-1", "options": {"effort": "low"}}},
        {"target": {"providerInstanceId": "inst-2", "model": "m-2", "options": {}}},
    ]

    # 2. Mixed brief_suffixes (sub_boss + worker write + worker read + image + remote) -> per-item.
    mixed = await recommend_t3_seats(
        [
            T3RecommendTask(
                task="带队重构", access="write", seat="worker-easy", swarm_role="sub_boss"
            ),
            T3RecommendTask(task="修个小错", access="write", seat="worker-easy"),
            T3RecommendTask(task="只读排查", access="read", seat="worker-easy"),
            T3RecommendTask(task="画张海报", access="write", seat="img-1"),
            T3RecommendTask(task="在远端跑测", access="read", remote=True),
        ],
        doc,
        probe_instance=ok,
        read_models=lambda _: None,
    )
    assert "brief_suffix" not in mixed
    r_sub, r_write, r_read, r_img, r_remote = mixed.get("results", [])
    assert "T3 组长" in r_sub.get("brief_suffix", "")
    assert r_write.get("brief_suffix") == T3_CHILD_ZH
    assert READ_ONLY_ZH in r_read.get("brief_suffix", "")
    assert "原生生图子代理" in r_img.get("brief_suffix", "")
    assert "T3 跨机主管" in r_remote.get("brief_suffix", "") and READ_ONLY_ZH in r_remote.get(
        "brief_suffix", ""
    )


@pytest.mark.asyncio
async def test_slim_non_t3_list_members_preserves_native_and_avoids_wrong_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import adapters, host, mcp_history, mcp_runtime, members
    from agentnave.mcp_projection import compact_json, without_empty_fields

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mcp_runtime, "HOST", host.Host(name="claude", source="env"))
    (tmp_path / "orchestration.json").write_text(
        json.dumps({"version": 1, "preset": "split"}), encoding="utf-8"
    )
    (tmp_path / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "picker": "boss",
                "enabled_roles": ["explorer"],
                "seats": [
                    {
                        "id": "explorer-easy",
                        "kind": "explorer",
                        "role": "通用探索",
                        "description": "通用探索",
                        "access": "read",
                        "difficulty": "easy",
                        "provider": "claude",
                        "model": "claude-haiku-4-5",
                        "effort": "low",
                    },
                    {
                        "id": "spec-1-easy",
                        "kind": "custom",
                        "role": "调研",
                        "description": "网页调研",
                        "access": "read",
                        "difficulty": "easy",
                        "provider": "claude",
                        "model": "claude-sonnet-4-5",
                        "effort": "medium",
                    },
                    {
                        "id": "spec-1-hard",
                        "kind": "custom",
                        "role": "调研",
                        "description": "网页调研",
                        "access": "read",
                        "difficulty": "hard",
                        "provider": "codex",
                        "model": "gpt-5",
                        "effort": "high",
                    },
                    {
                        "id": "spec-2-medium",
                        "kind": "custom",
                        "role": "调研",
                        "description": "代码调研",
                        "access": "write",
                        "difficulty": "medium",
                        "provider": "codex",
                        "model": "gpt-5-mini",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "members.json").write_text(
        json.dumps(
            {
                "version": 1,
                "clis": {
                    "claude": {
                        "models": {
                            "claude-haiku-4-5": {"efforts": ["low"]},
                            "claude-sonnet-4-5": {"efforts": ["medium"]},
                        }
                    },
                    "codex": {
                        "models": {
                            "gpt-5-mini": {},
                            "gpt-5": {"efforts": ["high"]},
                        }
                    },
                },
                "modes": {},
            }
        ),
        encoding="utf-8",
    )
    orig_get = adapters.get_adapter

    class _Installed:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

        def is_installed(self) -> bool:
            return True

    def _get_adapter(provider: str) -> object:
        return _Installed(orig_get(provider))

    monkeypatch.setattr(members, "get_adapter", _get_adapter)
    payload = await mcp_history.list_members()
    wire = cast(dict[str, Any], without_empty_fields(payload.model_dump(mode="json")))
    orch = cast(dict[str, Any], wire["orchestration"])
    # ADR-0037 + ADR-0174: same-CLI seat keeps native=True + provider/model/effort with counts.
    exp_easy = orch["explorer"]["easy"]
    assert exp_easy == {
        "candidates": 1,
        "usable": 1,
        "provider": "claude",
        "model": "claude-haiku-4-5",
        "effort": "low",
        "native": True,
    }
    # Custom seats merge only when (role, description, access) all match.
    custom = orch["custom_seats"]
    assert len(custom) == 2
    assert custom[0]["role"] == "调研" and custom[0]["description"] == "网页调研"
    assert custom[0]["seats"]["easy"] == {
        "id": "spec-1-easy",
        "candidates": 1,
        "usable": 1,
        "provider": "claude",
        "model": "claude-sonnet-4-5",
        "effort": "medium",
        "native": True,
    }
    assert custom[0]["seats"]["hard"] == {
        "id": "spec-1-hard",
        "candidates": 1,
        "usable": 1,
    }
    spec_hard = cast(
        dict[str, Any],
        without_empty_fields(
            (await mcp_history.list_members(seat="spec-1-hard")).model_dump(mode="json")
        ),
    )["seat"]
    assert spec_hard["candidates"] == [
        {
            "position": 0,
            "provider": "codex",
            "model": "gpt-5",
            "effort": "high",
            "available": True,
        }
    ]
    assert custom[1]["description"] == "代码调研" and custom[1]["access"] == "write"
    assert '"fallbacks":[]' not in compact_json(wire)

    # Image seat unavailable aggregates fallback reasons too (D3).
    from agentnave import provider_health

    (tmp_path / "seats.json").write_text(
        json.dumps(
            {
                "version": 1,
                "picker": "boss",
                "enabled_roles": [],
                "seats": [
                    {
                        "id": "image-generator",
                        "kind": "image",
                        "role": "生图",
                        "description": "画图",
                        "access": "write",
                        "provider": "codex",
                        "model": "gpt-5",
                        "fallbacks": [{"provider": "grok", "model": "grok-img"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    provider_health.record(tmp_path, "codex", "quota", "gpt-5")
    provider_health.record(tmp_path, "grok", "auth", "grok-img")
    img_payload = await mcp_history.list_members()
    img_wire = cast(dict[str, Any], without_empty_fields(img_payload.model_dump(mode="json")))
    img_status = img_wire["orchestration"]["image_generation"]["image-generator"]
    assert img_status["available"] is False
    assert "quota" in img_status["reason"] and "grok/grok-img" in img_status["reason"]
