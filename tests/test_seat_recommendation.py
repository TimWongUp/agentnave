"""Direction and difficulty are independent decisions shared by both dispatch paths."""

import json
from pathlib import Path
from typing import Literal

import pytest

from agentnave import decision_engine
from agentnave.decision_model import (
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
    Score,
    ScoreAnswer,
)
from agentnave.host import Host
from agentnave.seat_fallbacks import specialist_fallback_seat
from agentnave.seat_recommendation import (
    DecisionModelConfig,
    Direction,
    SeatQuestion,
    decide_seats,
    difficulty_index,
    seat_request,
)


def test_difficulty_rounds_up_close_neighbors_but_preserves_clear_answers() -> None:
    assert difficulty_index(ScoreAnswer(0.47, {0: 0.53, 1: 0.47})) == 1
    assert difficulty_index(ScoreAnswer(1.48, {1: 0.52, 2: 0.48})) == 2
    assert difficulty_index(ScoreAnswer(1.24, {1: 0.76, 2: 0.24})) == 1
    assert difficulty_index(ScoreAnswer(0.2)) == 0


@pytest.mark.asyncio
async def test_orthogonal_questions_keep_original_task_numbers_and_map_probabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    specialty = {
        "a": Direction("custom:art", "设计", "easy"),
        "b": Direction("custom:art", "设计", "hard"),
    }
    other = {"img": Direction("image:img", "生图")}
    questions = [
        SeatQuestion("one", specialty, 1),
        SeatQuestion("three", {**specialty, **other}, 3),
        SeatQuestion("four", {"a": specialty["a"], **other}, 4),
        SeatQuestion("five", {**specialty, **other}, 5),
    ]
    assert set(seat_request([SeatQuestion("single", specialty)]).questions) == {"difficulty"}

    class Client:
        calls = 0

        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            self.calls += 1
            assert list(request.questions) == [
                "difficulty1",
                "role3",
                "difficulty3",
                "role4",
                "role5",
                "difficulty5",
            ]
            role = request.questions["role3"]
            assert isinstance(role, Choice) and role.options == {
                "custom:art": "设计",
                "image:img": "生图",
            }
            score = request.questions["difficulty1"]
            assert isinstance(score, Score) and len(score.levels) == 3
            assert all(len(level) > 40 for level in score.levels)
            return {
                "difficulty1": ScoreAnswer(1),
                "role3": ChoiceAnswer("custom:art", {"custom:art": 0.7, "image:img": 0.3}),
                "difficulty3": ScoreAnswer(1.48, {1: 0.52, 2: 0.48}),
                "role4": ChoiceAnswer("image:img"),
                "role5": ChoiceAnswer("image:img"),
                "difficulty5": DecisionError("bad_response", "irrelevant"),
            }

    client = Client()

    def configured(_config: DecisionModelConfig) -> Client:
        return client

    monkeypatch.setattr(decision_engine, "client_for_config", configured)
    answers = await decide_seats(DecisionModelConfig(), questions)
    assert client.calls == 1
    assert answers == [
        ChoiceAnswer("a", {"a": 1.0}),
        ChoiceAnswer("b", {"b": 0.7, "img": 0.3}),
        ChoiceAnswer("img"),
        ChoiceAnswer("img"),
    ]


def test_fallback_uses_task_access_and_only_enabled_same_level_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    host = Host("codex", "env")

    def write(groups: list[str]) -> None:
        seats = [
            {
                "kind": kind,
                "id": name,
                "role": kind,
                "description": kind,
                "access": access,
                "difficulty": "easy",
                "provider": "claude",
                "model": "sonnet",
            }
            for kind, name, access in (
                ("custom", "logs", "read"),
                ("worker", "worker-easy", "write"),
                ("explorer", "explorer-easy", "read"),
            )
        ]
        (tmp_path / "seats.json").write_text(
            json.dumps({"version": 1, "enabled_roles": groups, "seats": seats})
        )

    write(["explorer", "worker"])
    cases: tuple[tuple[Literal["read", "write"] | None, str], ...] = (
        ("write", "worker-easy"),
        ("read", "explorer-easy"),
        (None, "explorer-easy"),
    )
    for access, expected in cases:
        fallback = specialist_fallback_seat("logs", host, access)
        assert fallback and fallback[0] == expected
    write(["worker"])
    fallback = specialist_fallback_seat("logs", host, "read")
    assert fallback and fallback[0] == "worker-easy"
    assert specialist_fallback_seat("logs", host) is None
    write([])
    assert specialist_fallback_seat("logs", host, "write") is None
