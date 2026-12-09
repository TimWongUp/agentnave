"""The service's one outbound HTTP module: transport, error mapping, and the keyed wire format
(questions as an object by key) that Gemini, System One and Perplexity share (ADR-0149)."""

from __future__ import annotations

import http.client
import json
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any, cast

from agentnave.decision_model import (
    Answer,
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
    Question,
    Score,
    ScoreAnswer,
    YesNo,
    YesNoAnswer,
)
from agentnave.decision_sources import is_loopback_host

TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 1_000_000
_MAX_DETAIL = 200


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def sanitize_error_text(text: str, secret: str | None = None) -> str:
    """Shorten error text and scrub any API key before returning it."""
    cleaned = text.replace(secret, "***") if secret else text
    return cleaned if len(cleaned) <= _MAX_DETAIL else cleaned[:_MAX_DETAIL] + "…"


def extract_error_message(detail: str) -> str:
    """Extract provider error.message / error / message from JSON, else return trimmed text."""
    try:
        document: object = json.loads(detail)
    except (ValueError, RecursionError):
        return detail.strip()
    if isinstance(document, dict):
        obj = cast(dict[str, object], document)
        error = obj.get("error")
        if isinstance(error, dict):
            message = cast(dict[str, object], error).get("message")
            if isinstance(message, str):
                return message
        elif isinstance(error, str):
            return error
        message = obj.get("message")
        if isinstance(message, str):
            return message
    return detail.strip()


def _http_error(
    exc: urllib.error.HTTPError,
    *,
    api_key: str | None,
    auth_on_400_api_key: bool,
) -> DecisionError:
    try:
        detail = exc.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
    except (OSError, http.client.HTTPException):
        detail = ""
    message = sanitize_error_text(extract_error_message(detail), api_key)
    status = exc.code
    if status == 429:
        return DecisionError("rate_limited", f"The decision model is rate limited: {message}")
    if status in (401, 403) or (
        auth_on_400_api_key and status == 400 and "api key" in message.lower()
    ):
        return DecisionError("auth", f"The decision model rejected the API key: {message}")
    return DecisionError("rejected", f"The decision model refused (HTTP {status}): {message}")


def _send_once(
    endpoint: str,
    data: bytes,
    headers: Mapping[str, str],
    *,
    timeout: float,
    api_key: str | None,
    auth_on_400_api_key: bool,
) -> bytes:
    parsed = urllib.parse.urlsplit(endpoint)
    handlers: list[urllib.request.BaseHandler] = (
        [urllib.request.ProxyHandler({}), NoRedirect()]
        if parsed.hostname and is_loopback_host(parsed.hostname)
        else [NoRedirect()]
    )
    try:
        request = urllib.request.Request(endpoint, data=data, headers=dict(headers), method="POST")
        with urllib.request.build_opener(*handlers).open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise DecisionError("bad_response", "The decision model reply is too large.")
            remaining = getattr(response, "length", None)
            if isinstance(remaining, int) and remaining > 0:
                raise http.client.IncompleteRead(raw, remaining)
            return raw
    except urllib.error.HTTPError as exc:
        raise _http_error(exc, api_key=api_key, auth_on_400_api_key=auth_on_400_api_key) from None
    except (OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        raise DecisionError(
            "network",
            f"The decision model is unreachable: {sanitize_error_text(str(reason), api_key)}",
        ) from None
    except ValueError:
        # What the HTTP library quotes of a bad header value could be the key itself.
        raise DecisionError("network", "The decision model request could not be sent.") from None


def post_json(
    endpoint: str,
    document: dict[str, Any],
    headers: Mapping[str, str],
    *,
    timeout: float = TIMEOUT_SECONDS,
    api_key: str | None = None,
    auth_on_400_api_key: bool = False,
    max_request_bytes: int | None = None,
) -> object:
    """POST JSON with stdlib urllib, no redirects, loopback proxy bypass, and 1 network retry.

    max_request_bytes: the source's published limit on text and schema; a larger request is
    refused before it is sent."""
    data = json.dumps(document).encode()
    if max_request_bytes is not None and len(data) > max_request_bytes:
        raise DecisionError(
            "rejected",
            f"The decision request is {len(data)} bytes of text and schema; this source accepts "
            f"at most {max_request_bytes} bytes, so it was not sent.",
        )
    try:
        raw = _send_once(
            endpoint,
            data,
            headers,
            timeout=timeout,
            api_key=api_key,
            auth_on_400_api_key=auth_on_400_api_key,
        )
    except DecisionError as exc:
        if exc.code != "network":
            raise
        raw = _send_once(
            endpoint,
            data,
            headers,
            timeout=timeout,
            api_key=api_key,
            auth_on_400_api_key=auth_on_400_api_key,
        )
    try:
        body: object = json.loads(raw)
    except (ValueError, RecursionError):
        raise DecisionError("bad_response", "The decision model reply is not JSON.") from None
    return body


def finite_number(value: object) -> float | None:
    """Return value as a finite float, or None for bool, non-numeric, NaN, Inf, or overflow."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def require_object(value: object, key: str) -> dict[str, Any]:
    found = cast(dict[str, Any], value).get(key) if isinstance(value, dict) else None
    if not isinstance(found, dict):
        raise DecisionError("bad_response", f"The decision model reply has no {key} object.")
    return cast(dict[str, Any], found)


def check_answer_type(answer: Mapping[str, Any], expected: str, key: str) -> None:
    """A refusal, or an answer of another type, is no answer (a type left out is tolerated)."""
    kind = answer.get("type")
    if kind == "refusal":
        raise DecisionError("bad_response", f"The decision model refused to answer {key}.")
    if kind is not None and kind != expected:
        raise DecisionError("bad_response", f"The decision model answered {key} with {kind!r}.")


def validate_choice(answer: Mapping[str, Any], options: Mapping[str, str]) -> str:
    choice = answer.get("choice")
    if not isinstance(choice, str) or choice not in options:
        raise DecisionError("bad_response", "The decision model chose no listed option.")
    return choice


def parse_confidence(answer: Mapping[str, Any]) -> float | None:
    confidence = answer.get("confidence")
    if confidence is None:
        return None
    parsed = finite_number(confidence)
    if parsed is None:
        raise DecisionError("bad_response", "The decision model returned an unreadable confidence.")
    return parsed


def _unreadable_probabilities() -> DecisionError:
    return DecisionError("bad_response", "The decision model returned unreadable probabilities.")


def parse_probability(answer: Mapping[str, Any], field_name: str) -> float:
    """A yes/no probability: a finite number from 0 to 1."""
    value = finite_number(answer.get(field_name))
    if value is None or not 0 <= value <= 1:
        raise DecisionError(
            "bad_response", "The decision model returned an unreadable probability."
        )
    return value


def parse_score(answer: Mapping[str, Any], levels: int) -> float:
    """A score: a finite level index from 0 to the last level, possibly between levels."""
    value = finite_number(answer.get("score"))
    if value is None or not -1e-6 <= value <= levels - 1 + 1e-6:
        raise DecisionError("bad_response", "The decision model returned an unreadable score.")
    return value


def level_index(value: object, levels: int) -> int | None:
    """A level index as a reply writes it ("0", "1", ... or 0, 1, ...); None when not a level."""
    if isinstance(value, str) and value.isdigit() and value.isascii():
        index = int(value)
    elif isinstance(value, int) and not isinstance(value, bool):
        index = value
    else:
        return None
    return index if 0 <= index < levels else None


def parse_probability_dict(
    answer: Mapping[str, Any], options: Mapping[str, str]
) -> dict[str, float]:
    probabilities = answer.get("probabilities")
    if probabilities is None:
        return {}
    if not isinstance(probabilities, dict):
        raise _unreadable_probabilities()
    result: dict[str, float] = {}
    for key, value in cast(dict[object, object], probabilities).items():
        number = finite_number(value)
        if not isinstance(key, str) or number is None:
            raise _unreadable_probabilities()
        if key in options:
            result[key] = number
    return result


def parse_level_probability_dict(answer: Mapping[str, Any], levels: int) -> dict[int, float]:
    """Score probabilities keyed by level index strings; keys that name no level are left out."""
    probabilities = answer.get("probabilities")
    if probabilities is None:
        return {}
    if not isinstance(probabilities, dict):
        raise _unreadable_probabilities()
    result: dict[int, float] = {}
    for key, value in cast(dict[object, object], probabilities).items():
        number = finite_number(value)
        if not isinstance(key, str) or number is None:
            raise _unreadable_probabilities()
        index = level_index(key, levels)
        if index is not None:
            result[index] = number
    return result


# The keyed wire format: questions and answers are objects by question key.

_KEYED_TYPES: dict[type[Question], str] = {YesNo: "noul", Choice: "choice", Score: "score"}


def keyed_question(question: Question) -> dict[str, Any]:
    document: dict[str, Any] = {
        "type": _KEYED_TYPES[type(question)],
        "instructions": question.instructions,
    }
    if isinstance(question, Choice):
        document["criteria"] = dict(question.options)
    elif isinstance(question, Score):
        document["criteria"] = list(question.levels)
    return document


def build_keyed_request(model: str, request: DecisionRequest, *, text_key: str) -> dict[str, Any]:
    """{"model", <text_key>: input, "questions": {key: {"type", "instructions", "criteria"?}}}."""
    return {
        "model": model,
        text_key: request.input,
        "questions": {key: keyed_question(one) for key, one in request.questions.items()},
    }


def parse_keyed_answer(answer: dict[str, Any], question: Question, key: str) -> Answer:
    check_answer_type(answer, _KEYED_TYPES[type(question)], key)
    if isinstance(question, YesNo):
        return YesNoAnswer(parse_probability(answer, "noul"), parse_confidence(answer))
    if isinstance(question, Choice):
        choice = validate_choice(answer, question.options)
        return ChoiceAnswer(
            choice, parse_probability_dict(answer, question.options), parse_confidence(answer)
        )
    levels = len(question.levels)
    return ScoreAnswer(
        parse_score(answer, levels),
        parse_level_probability_dict(answer, levels),
        parse_confidence(answer),
    )


def parse_keyed_response(body: object, request: DecisionRequest) -> Answers:
    """answers.<key> for each question; a missing or unusable one fails only itself."""
    answers = require_object(body, "answers")
    results: Answers = {}
    for key, question in request.questions.items():
        try:
            results[key] = parse_keyed_answer(require_object(answers, key), question, key)
        except DecisionError as exc:
            results[key] = exc
    return results
