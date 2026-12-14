"""OpenAI Decisions API client for gpt-6-luna (ADR-0123, ADR-0149)."""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from typing import Any, cast

from agentnave.decision_http import (
    TIMEOUT_SECONDS,
    check_answer_type,
    finite_number,
    level_index,
    parse_confidence,
    parse_probability,
    parse_score,
    post_json,
    validate_choice,
)
from agentnave.decision_model import (
    Answer,
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
    FileInput,
    ImageInput,
    Question,
    Score,
    ScoreAnswer,
    YesNo,
    YesNoAnswer,
)
from agentnave.decision_sources import OPENAI_MODEL

ENDPOINT = "https://api.openai.com/v1/decisions"

_TYPES: dict[type[Question], str] = {YesNo: "predicate", Choice: "choice", Score: "score"}


def _question(key: str, question: Question) -> dict[str, Any]:
    document: dict[str, Any] = {
        "type": _TYPES[type(question)],
        "name": key,
        "instructions": question.instructions,
    }
    if isinstance(question, Choice):
        document["choices"] = [
            {"value": value, "description": description}
            for value, description in question.options.items()
        ]
    elif isinstance(question, Score):
        document["levels"] = [{"label": level} for level in question.levels]
    return document


def build_request(request: DecisionRequest, *, model: str = OPENAI_MODEL) -> dict[str, Any]:
    """input, and an array of named predicate, choice (choices) or score (levels) questions."""
    if isinstance(request.input, FileInput):
        raise DecisionError(
            "rejected", "OpenAI does not accept uploaded audio, video or PDF files."
        )
    if isinstance(request.input, ImageInput):
        encoded = base64.b64encode(request.input.data).decode("ascii")
        content: list[dict[str, Any]] = []
        if request.input.text:
            content.append({"type": "input_text", "text": request.input.text})
        content.append(
            {
                "type": "input_image",
                "image_url": f"data:{request.input.mime_type};base64,{encoded}",
            }
        )
        wire_input: Any = [{"role": "user", "content": content}]
    else:
        wire_input = request.input
    return {
        "model": model,
        "input": wire_input,
        "questions": [_question(key, one) for key, one in request.questions.items()],
    }


def _answers_list(body: object) -> list[object]:
    answers = cast(dict[str, object], body).get("answers") if isinstance(body, dict) else None
    if not isinstance(answers, list):
        raise DecisionError("bad_response", "The decision model reply has no answers list.")
    return cast(list[object], answers)


def _unreadable() -> DecisionError:
    return DecisionError("bad_response", "The decision model returned unreadable probabilities.")


def _probability_items(answer: Mapping[str, Any]) -> list[dict[str, object]]:
    raw = answer.get("probabilities")
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(
        isinstance(entry, dict) for entry in cast(list[object], raw)
    ):
        raise _unreadable()
    return cast(list[dict[str, object]], raw)


def _choice_probabilities(
    answer: Mapping[str, Any], options: Mapping[str, str]
) -> dict[str, float]:
    result: dict[str, float] = {}
    for item in _probability_items(answer):
        value = item.get("value")
        prob = finite_number(item.get("probability"))
        if not isinstance(value, str) or prob is None or not 0 <= prob <= 1:
            raise _unreadable()
        if value in options:
            result[value] = prob
    return result


def _level_probabilities(answer: Mapping[str, Any], levels: int) -> dict[int, float]:
    result: dict[int, float] = {}
    for item in _probability_items(answer):
        value = item.get("value")
        prob = finite_number(item.get("probability"))
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or prob is None
            or not 0 <= prob <= 1
        ):
            raise _unreadable()
        index = level_index(value, levels)
        if index is not None:
            result[index] = prob
    return result


def _parse_answer(answer: dict[str, Any], question: Question, key: str) -> Answer:
    check_answer_type(answer, _TYPES[type(question)], key)
    if isinstance(question, YesNo):
        return YesNoAnswer(parse_probability(answer, "probability"), parse_confidence(answer))
    if isinstance(question, Choice):
        choice = validate_choice(answer, question.options)
        return ChoiceAnswer(
            choice, _choice_probabilities(answer, question.options), parse_confidence(answer)
        )
    levels = len(question.levels)
    return ScoreAnswer(
        parse_score(answer, levels),
        _level_probabilities(answer, levels),
        parse_confidence(answer),
    )


def _match_answer(
    answers: Sequence[object],
    by_name: Mapping[str, dict[str, Any]],
    key: str,
    index: int,
) -> dict[str, Any]:
    found = by_name.get(key)
    if found is not None:
        return found
    if index < len(answers) and isinstance(answers[index], dict):
        positional = cast(dict[str, Any], answers[index])
        if positional.get("name") is None:
            return positional
    raise DecisionError("bad_response", f"The decision model reply has no {key} answer.")


def _index_named_answers(answers: Sequence[object]) -> dict[str, dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    for entry in answers:
        if isinstance(entry, dict):
            item = cast(dict[str, Any], entry)
            name = item.get("name")
            if isinstance(name, str):
                by_name.setdefault(name, item)
    return by_name


def parse_response(body: object, request: DecisionRequest) -> Answers:
    """Answers matched by name, or by position when unnamed; a refused or bad one fails alone."""
    answers = _answers_list(body)
    by_name = _index_named_answers(answers)
    results: Answers = {}
    for index, (key, question) in enumerate(request.questions.items()):
        try:
            results[key] = _parse_answer(_match_answer(answers, by_name, key, index), question, key)
        except DecisionError as exc:
            results[key] = exc
    return results


class OpenAIDecisionClient:
    """OpenAI Decisions API client using Bearer authorization."""

    def __init__(
        self,
        api_key: str,
        model: str = OPENAI_MODEL,
        endpoint: str = ENDPOINT,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self._key = api_key
        self._model = model
        self._endpoint = endpoint
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"content-type": "application/json", "authorization": f"Bearer {self._key}"}

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        body = post_json(
            self._endpoint,
            build_request(request, model=self._model),
            self._headers(),
            timeout=self._timeout if timeout is None else timeout,
            api_key=self._key,
        )
        return parse_response(body, request)
