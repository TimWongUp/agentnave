"""Candidate weights of a random seat draw (ADR-0093): the draw itself and the files it reads."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentnave import seat_fallbacks
from agentnave.members import ReviewFile
from agentnave.orchestration_roles import CustomSeat, ReviewSeat, SeatChoice, SeatsFile
from agentnave.review_slots import ReviewSlotsFile
from agentnave.seat_fallbacks import weighted_index, weighted_order
from agentnave.t3_seats import T3SeatsFile

APP_FILES = Path(__file__).parent / "fixtures" / "app-files"


def test_every_roll_lands_on_one_candidate_in_proportion_to_its_weight() -> None:
    weights = [2, 5, 3]
    hits = Counter(weighted_index(weights, lambda _total, roll=roll: roll) for roll in range(10))
    assert hits == {0: 2, 1: 5, 2: 3}
    totals: list[int] = []
    weighted_index(weights, lambda total: (totals.append(total), 0)[1])
    assert totals == [10]


def test_the_default_draw_takes_the_os_entropy_source(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []

    def randbelow(total: int) -> int:
        asked.append(total)
        return total - 1

    monkeypatch.setattr(seat_fallbacks.secrets, "randbelow", randbelow)
    assert weighted_index([1, 1, 4]) == 2
    assert asked == [6]


def test_real_draws_follow_the_weights() -> None:
    hits = Counter(weighted_index([1, 3]) for _ in range(20000))
    assert abs(hits[1] / 20000 - 0.75) < 0.03


def test_an_order_draws_every_candidate_once_without_replacement() -> None:
    rolls = iter([4, 0])
    order = weighted_order(["a", "b", "c"], [1, 3, 6], lambda _total: next(rolls))
    # Roll 4 of 10 falls in c's range; roll 0 of the remaining 4 in a's; b is left last.
    assert order == ["c", "a", "b"]
    # Over every first roll, each candidate leads in proportion to its weight.
    leads: Counter[str] = Counter()
    for first in range(10):
        rolls = iter([first, 0])
        ordered = weighted_order(
            ["a", "b", "c"], [1, 3, 6], lambda _total, rolls=rolls: next(rolls)
        )
        assert sorted(ordered) == ["a", "b", "c"]
        leads[ordered[0]] += 1
    assert leads == {"a": 1, "b": 3, "c": 6}


def _seat(**extra: object) -> dict[str, object]:
    return {
        "id": "custom-0",
        "kind": "custom",
        "role": "排查",
        "description": "分析日志",
        "access": "read",
        "difficulty": "easy",
        "provider": "claude",
        "model": "sonnet",
        **extra,
    }


@pytest.mark.parametrize("weight", range(2, 11))
def test_weights_two_to_ten_save_and_read_back(weight: int) -> None:
    seat = CustomSeat.model_validate(
        _seat(weight=weight, fallbacks=[{"provider": "codex", "model": "m", "weight": weight}])
    )
    dumped = seat.model_dump(mode="json")
    assert dumped["weight"] == weight and dumped["fallbacks"][0]["weight"] == weight
    assert CustomSeat.model_validate(dumped).review_seat().weights() == [weight, weight]


def test_a_weight_of_one_is_left_out_so_unweighted_files_stay_as_before() -> None:
    choice = SeatChoice.model_validate({"provider": "claude", "model": "m", "weight": 1})
    assert "weight" not in choice.model_dump(mode="json")
    assert "weight" not in SeatChoice(provider="claude", model="m").model_dump(mode="json")


@pytest.mark.parametrize("weight", [0, -1, 11, 2.0, True, "3", None])
def test_a_weight_outside_one_to_ten_or_not_an_integer_is_refused(weight: object) -> None:
    with pytest.raises(ValidationError):
        SeatChoice.model_validate_json(
            json.dumps({"provider": "claude", "model": "m", "weight": weight})
        )


def test_a_weight_does_not_make_a_candidate_another_one() -> None:
    assert SeatChoice(provider="claude", model="m", weight=4).key() == ("claude", None, "m")
    with pytest.raises(ValidationError, match="unique provider, account and model"):
        ReviewSeat.model_validate(
            {
                "provider": "claude",
                "model": "m",
                "weight": 2,
                "fallbacks": [{"provider": "claude", "model": "m", "weight": 5}],
            }
        )


def test_image_seats_and_review_slots_take_no_weight_but_one() -> None:
    image = {
        "id": "image-generator",
        "kind": "image",
        "role": "生图",
        "description": "生成图片",
        "access": "write",
        "provider": "codex",
        "model": "m",
    }
    CustomSeat.model_validate({**image, "weight": 1})
    with pytest.raises(ValidationError, match="an image seat takes no candidate weight"):
        CustomSeat.model_validate(
            {**image, "fallbacks": [{"provider": "claude", "model": "x", "weight": 2}]}
        )
    review = {"provider": "claude", "model": "opus"}
    ReviewFile.model_validate(
        {"version": 1, "seats": {"security-reviewer": {**review, "weight": 1}}}
    )
    with pytest.raises(ValidationError, match="a review slot takes no candidate weight"):
        ReviewFile.model_validate(
            {"version": 1, "seats": {"security-reviewer": {**review, "weight": 2}}}
        )
    with pytest.raises(ValidationError, match="a review slot"):
        ReviewSlotsFile.model_validate(
            {"version": 1, "t3": {"review-main": [{"instance": "i", "model": "m", "weight": 3}]}}
        )


@pytest.mark.parametrize(("folder", "model"), [("seats", SeatsFile), ("t3-seats", T3SeatsFile)])
def test_the_weighted_golden_samples_read_back_byte_for_byte(
    folder: str, model: type[SeatsFile] | type[T3SeatsFile]
) -> None:
    raw = (APP_FILES / folder / "valid-weights.json").read_text(encoding="utf-8")
    document = model.model_validate_json(raw)
    dumped = document.model_dump(mode="json", exclude_unset=True)
    assert json.dumps(dumped, ensure_ascii=False, indent=2) + "\n" == raw


def test_a_promoted_candidate_takes_its_own_weight_into_the_primary_place() -> None:
    from agentnave.retired_providers import without_retired

    seat = _seat(
        provider="devin",
        model="swe",
        weight=3,
        fallbacks=[
            {"provider": "claude", "model": "opus", "weight": 5},
            {"provider": "codex", "model": "o3"},
        ],
    )
    other = _seat(
        id="custom-1",
        difficulty="hard",
        provider="devin",
        model="swe",
        weight=4,
        fallbacks=[{"provider": "codex", "model": "o3"}],
    )
    cleaned = json.loads(
        without_retired("seats.json", json.dumps({"version": 1, "seats": [seat, other]}))
    )
    assert cleaned["seats"][0]["weight"] == 5
    assert cleaned["seats"][0]["fallbacks"] == [{"provider": "codex", "model": "o3"}]
    assert "weight" not in cleaned["seats"][1]
