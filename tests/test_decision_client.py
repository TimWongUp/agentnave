from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fake_gemini_files import KEY as FILES_KEY
from fake_gemini_files import FakeGeminiFiles

from agentnave.decision_gemini import (
    ENDPOINT,
    GeminiDecisionClient,
    GeminiFiles,
    UploadCancelled,
    build_request,
    parse_response,
)
from agentnave.decision_model import (
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionKeysFileError,
    DecisionRequest,
    FileInput,
    Score,
    ScoreAnswer,
    YesNo,
    YesNoAnswer,
    read_decision_key,
)
from agentnave.decision_openai import build_request as openai_build_request
from agentnave.decision_systemone import build_request as systemone_build_request
from agentnave.seat_recommendation import INSTRUCTIONS

KEY = "AIza-secret-key"
CANDIDATES = {"a": "role a | tags: coding", "b": "role b | tags: writing"}
GOOD = {
    "answers": {"seat": {"choice": "b", "probabilities": {"a": 0.2, "b": 0.8}, "confidence": 0.9}}
}
FIXTURES = Path(__file__).parent / "fixtures" / "decision"


def _one(text: str, candidates: dict[str, str] = CANDIDATES) -> DecisionRequest:
    return DecisionRequest(text, {"seat": Choice(INSTRUCTIONS, candidates)})


def _many(*questions: tuple[str, dict[str, str]]) -> DecisionRequest:
    return DecisionRequest(
        "\n\n".join(f"[seat{i}]\n{text}" for i, (text, _) in enumerate(questions, 1)),
        {
            f"seat{i}": Choice(
                f"{INSTRUCTIONS} Decide only for the task marked [seat{i}].", options
            )
            for i, (_, options) in enumerate(questions, 1)
        },
    )


def _seat(answers: Answers) -> ChoiceAnswer:
    found = answers["seat"]
    if isinstance(found, DecisionError):
        raise found
    assert isinstance(found, ChoiceAnswer)
    return found


type Reply = tuple[int, dict[str, str], bytes]


class _Endpoint:
    """A local stand-in for the decision API; nothing here leaves the machine."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], Any]] = []
        self.reply: Callable[[], Reply] = lambda: (200, {}, json.dumps(GOOD).encode())
        # When set, answers from the request body instead of reply.
        self.respond: Callable[[Any], Reply] | None = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["content-length"]))
                headers = {key.lower(): value for key, value in self.headers.items()}
                document = json.loads(body)
                owner.requests.append((self.path, headers, document))
                status, extra, payload = owner.respond(document) if owner.respond else owner.reply()
                self.send_response(status)
                for key, value in extra.items():
                    self.send_header(key, value)
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1beta/decisions"

    def client(self, timeout: float = 5) -> GeminiDecisionClient:
        return GeminiDecisionClient(KEY, self.url, timeout)


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Endpoint]:
    # A configured proxy must not carry the local calls.
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    found = _Endpoint()
    yield found
    found.server.shutdown()
    found.server.server_close()


def _not_json() -> Reply:
    return 200, {}, b"not json"


def _error(status: int, message: str, **headers: str) -> Callable[[], Reply]:
    body = json.dumps({"error": {"code": status, "message": message}}).encode()
    return lambda: (status, headers, body)


def test_request_and_response_follow_the_documented_formats(endpoint: _Endpoint) -> None:
    assert ENDPOINT == "https://generativelanguage.googleapis.com/v1beta/decisions"
    answers = endpoint.client().evaluate(_one("Task: add a switch"))
    assert answers == {"seat": ChoiceAnswer("b", {"a": 0.2, "b": 0.8}, 0.9)}
    [(path, headers, body)] = endpoint.requests
    assert path == "/v1beta/decisions"
    assert headers["x-goog-api-key"] == KEY and headers["content-type"] == "application/json"
    assert body == {
        "model": "gemini-decision-2",
        "input": "Task: add a switch",
        "questions": {
            "seat": {"type": "choice", "instructions": INSTRUCTIONS, "criteria": CANDIDATES}
        },
    }
    assert KEY not in json.dumps(body)
    assert build_request(_one("Task: add a switch")) == body
    # The model saved for the source is the one asked.
    GeminiDecisionClient(KEY, endpoint.url, 5, model="gemini-decision-1").evaluate(
        _one("Task: add a switch")
    )
    assert endpoint.requests[-1][2]["model"] == "gemini-decision-1"


def test_seat_requests_only_change_the_specialty_instruction() -> None:
    """The seat questions each original source is sent, as recorded before ADR-0149."""
    from agentnave import decision_openai, decision_systemone

    golden = json.loads((FIXTURES / "seat-requests.json").read_text(encoding="utf-8"))
    tasks = [(text, candidates) for text, candidates in golden["tasks"]]
    single, batch = _one(*tasks[0]), _many(*tasks)
    for provider, expected in golden["requests"].items():
        model = expected["model"]
        if provider == "gemini":
            built = [build_request(single, model=model), build_request(batch, model=model)]
        elif provider == "openai":
            built = [
                decision_openai.build_request(single, model=model),
                decision_openai.build_request(batch, model=model),
            ]
        else:
            built = [
                decision_systemone.build_request(model, single),
                decision_systemone.build_request(model, batch),
            ]
        old = json.loads(golden["requests"]["gemini"]["single"])["questions"]["seat"][
            "instructions"
        ]
        assert [json.dumps(one) for one in built] == [
            expected[key].replace(old, INSTRUCTIONS) for key in ("single", "batch")
        ], provider


def test_several_tasks_go_in_one_request_with_one_question_each(endpoint: _Endpoint) -> None:
    other = {"c": "role c | tags: review", "d": "role d"}
    request = _many(("Task: one", CANDIDATES), ("Task: two", other))
    endpoint.reply = lambda: (
        200,
        {},
        json.dumps(
            {
                "answers": {
                    "seat1": {
                        "choice": "a",
                        "probabilities": {"a": 0.7, "b": 0.3},
                        "confidence": 0.7,
                    },
                    "seat2": {"choice": "c"},
                }
            }
        ).encode(),
    )
    assert endpoint.client().evaluate(request) == {
        "seat1": ChoiceAnswer("a", {"a": 0.7, "b": 0.3}, 0.7),
        "seat2": ChoiceAnswer("c"),
    }
    [(path, headers, body)] = endpoint.requests
    assert path == "/v1beta/decisions" and headers["x-goog-api-key"] == KEY
    assert body == build_request(request)
    assert set(body["questions"]) == {"seat1", "seat2"}
    assert [body["questions"][key]["criteria"] for key in ("seat1", "seat2")] == [CANDIDATES, other]
    assert "[seat1]\nTask: one" in body["input"] and "[seat2]\nTask: two" in body["input"]
    assert KEY not in json.dumps(body)


def test_a_bad_answer_fails_only_its_own_question(endpoint: _Endpoint) -> None:
    request = _many(("one", CANDIDATES), ("two", CANDIDATES))
    for answers in (
        {"seat1": {"choice": "z"}, "seat2": {"choice": "b"}},
        {"seat2": {"choice": "b"}},
        # OpenRouter's documented refusal, and an answer of another type.
        {"seat1": {"type": "refusal"}, "seat2": {"type": "choice", "choice": "b"}},
        {"seat1": {"type": "noul", "noul": 0.5}, "seat2": {"choice": "b"}},
    ):
        endpoint.reply = lambda answers=answers: (
            200,
            {},
            json.dumps({"answers": answers}).encode(),
        )
        found = endpoint.client().evaluate(request)
        assert isinstance(found["seat1"], DecisionError) and found["seat1"].code == "bad_response"
        assert found["seat2"] == ChoiceAnswer("b")


def test_a_failed_request_fails_as_a_whole_and_is_not_retried(endpoint: _Endpoint) -> None:
    request = _many(("one", CANDIDATES), ("two", CANDIDATES))
    endpoint.reply = _error(429, "quota exceeded")
    with pytest.raises(DecisionError) as raised:
        endpoint.client().evaluate(request)
    assert raised.value.code == "rate_limited" and len(endpoint.requests) == 1
    endpoint.reply = lambda: (200, {}, b"{}")
    with pytest.raises(DecisionError) as raised:
        endpoint.client().evaluate(request)
    assert raised.value.code == "bad_response"


@pytest.mark.parametrize("body", [{}, [], {"answers": []}])
def test_a_reply_without_an_answers_object_fails_the_request(body: object) -> None:
    with pytest.raises(DecisionError) as raised:
        parse_response(body, _one("task"))
    assert raised.value.code == "bad_response"


@pytest.mark.parametrize(
    "answers",
    [
        {},
        {"seat": {"choice": "z"}},
        {"seat": {"choice": 3}},
        {"seat": {"choice": "a", "probabilities": [0.5, 0.5]}},
        {"seat": {"choice": "a", "probabilities": {"a": "high"}}},
        {"seat": {"choice": "a", "confidence": "high"}},
        {"seat": {"type": "refusal"}},
    ],
)
def test_unexpected_answers_are_bad_responses(answers: object) -> None:
    found = parse_response({"answers": answers}, _one("task"))["seat"]
    assert isinstance(found, DecisionError) and found.code == "bad_response"


def test_a_missing_probabilities_or_confidence_is_tolerated() -> None:
    assert parse_response({"answers": {"seat": {"choice": "a"}}}, _one("task")) == {
        "seat": ChoiceAnswer("a")
    }


LEVELS = (
    "Cosmetic: appearance only, no lost functionality.",
    "Workaround available: a task fails, but another way works.",
    "Fully blocked: a task fails with no workaround.",
)
MIXED = DecisionRequest(
    "Export fails in Safari but works in Chrome.",
    {
        "is_defect": YesNo("Is the customer reporting a product defect?"),
        "severity": Score("How severe is this issue for the user?", LEVELS),
    },
)


def test_keyed_sources_ask_and_read_yes_no_and_score_questions(endpoint: _Endpoint) -> None:
    from agentnave.decision_systemone import build_request as build_state_request

    keyed_questions = {
        "is_defect": {
            "type": "noul",
            "instructions": "Is the customer reporting a product defect?",
        },
        "severity": {
            "type": "score",
            "instructions": "How severe is this issue for the user?",
            "criteria": list(LEVELS),
        },
    }
    assert build_request(MIXED) == {
        "model": "gemini-decision-2",
        "input": MIXED.input,
        "questions": keyed_questions,
    }
    assert build_state_request("jev-latest", MIXED) == {
        "model": "jev-latest",
        "state": MIXED.input,
        "questions": keyed_questions,
    }
    # Answers as Google's Decisions API documents them.
    endpoint.reply = lambda: (
        200,
        {},
        json.dumps(
            {
                "answers": {
                    "is_defect": {"type": "noul", "noul": 0.03, "confidence": 0.97},
                    "severity": {
                        "type": "score",
                        "score": 1.12,
                        "legend": {str(index): level for index, level in enumerate(LEVELS)},
                        "probabilities": {"0": 0.03, "1": 0.83, "2": 0.15},
                        "confidence": 0.83,
                    },
                },
                "usage": {"input_tokens": 120, "output_tokens": 0},
            }
        ).encode(),
    )
    assert endpoint.client().evaluate(MIXED) == {
        "is_defect": YesNoAnswer(0.03, 0.97),
        "severity": ScoreAnswer(1.12, {0: 0.03, 1: 0.83, 2: 0.15}, 0.83),
    }
    # TypeSafe's documented answers: no confidence on noul.
    assert parse_response(
        {
            "answers": {
                "is_defect": {"type": "noul", "noul": 0.98},
                "severity": {
                    "type": "score",
                    "score": 1.7,
                    "confidence": 0.55,
                    "legend": {"0": "a", "1": "b", "2": "c"},
                    "probabilities": {"0": 0.1, "1": 0.1, "2": 0.8},
                },
            }
        },
        MIXED,
    ) == {
        "is_defect": YesNoAnswer(0.98),
        "severity": ScoreAnswer(1.7, {0: 0.1, 1: 0.1, 2: 0.8}, 0.55),
    }


@pytest.mark.parametrize(
    ("is_defect", "severity"),
    [
        ({"type": "noul"}, {"type": "score", "score": 3}),
        ({"type": "noul", "noul": 1.5}, {"type": "score", "score": -1}),
        ({"type": "noul", "noul": "yes"}, {"type": "score", "score": "high"}),
        ({"type": "choice", "choice": "a"}, {"type": "score", "probabilities": [0.5]}),
    ],
)
def test_unusable_yes_no_and_score_answers_fail_only_themselves(
    is_defect: object, severity: object
) -> None:
    found = parse_response({"answers": {"is_defect": is_defect, "severity": severity}}, MIXED)
    assert all(
        isinstance(answer, DecisionError) and answer.code == "bad_response"
        for answer in found.values()
    )


def test_questions_follow_the_rules_every_source_accepts() -> None:
    for bad in (
        lambda: DecisionRequest("x", {}),
        lambda: DecisionRequest("x", {"has space": YesNo("q")}),
        lambda: DecisionRequest("x", {"k" * 65: YesNo("q")}),
        lambda: Choice("q", {"only": ""}),
        lambda: Score("q", ("one",)),
        lambda: Score("q", tuple(str(index) for index in range(11))),
        lambda: Score("q", ("low", "")),
    ):
        with pytest.raises(ValueError):
            bad()


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (_error(429, "quota exceeded"), "rate_limited"),
        (_error(401, "unauthorized"), "auth"),
        (_error(403, "forbidden"), "auth"),
        # Google reports a wrong key as 400, and an unsupported region as a refusal.
        (_error(400, "API key not valid. Please pass a valid API key."), "auth"),
        (_error(400, "User location is not supported for the API use."), "rejected"),
        (_error(500, "internal"), "rejected"),
        (_not_json, "bad_response"),
    ],
)
def test_http_failures_are_told_apart_and_never_retried(
    endpoint: _Endpoint, reply: Callable[[], Reply], code: str
) -> None:
    endpoint.reply = reply
    with pytest.raises(DecisionError) as raised:
        endpoint.client().evaluate(_one("task"))
    assert raised.value.code == code
    assert len(endpoint.requests) == 1
    if code == "rejected" and "location" in raised.value.message:
        assert "not supported" in raised.value.message


def test_redirects_are_not_followed(endpoint: _Endpoint) -> None:
    other = _Endpoint()
    try:
        endpoint.reply = lambda: (302, {"location": other.url}, b"")
        with pytest.raises(DecisionError) as raised:
            endpoint.client().evaluate(_one("task"))
        assert raised.value.code == "rejected" and "302" in raised.value.message
        assert other.requests == []
    finally:
        other.server.shutdown()
        other.server.server_close()


def test_error_details_are_truncated_and_never_hold_the_key(endpoint: _Endpoint) -> None:
    endpoint.reply = _error(400, f"bad request {KEY} " + "x" * 5000)
    with pytest.raises(DecisionError) as raised:
        endpoint.client().evaluate(_one("task"))
    assert KEY not in raised.value.message and "***" in raised.value.message
    assert len(raised.value.message) < 400


def test_unreachable_and_slow_endpoints_are_network_errors(endpoint: _Endpoint) -> None:
    def slow() -> Reply:
        time.sleep(1)
        return 200, {}, json.dumps(GOOD).encode()

    endpoint.reply = slow
    with pytest.raises(DecisionError) as raised:
        endpoint.client(timeout=0.2).evaluate(_one("task"))
    assert raised.value.code == "network" and KEY not in raised.value.message
    assert len(endpoint.requests) == 2  # one retry, then the error
    # A timeout passed with the call overrides the client's.
    with pytest.raises(DecisionError) as raised:
        endpoint.client(timeout=5).evaluate(_one("task"), timeout=0.2)
    assert raised.value.code == "network" and len(endpoint.requests) == 4
    url = endpoint.url
    endpoint.server.shutdown()
    endpoint.server.server_close()
    with pytest.raises(DecisionError) as refused:
        GeminiDecisionClient(KEY, url, 1).evaluate(_one("task"))
    assert refused.value.code == "network" and KEY not in refused.value.message


def test_one_network_failure_is_retried(endpoint: _Endpoint) -> None:
    def slow_once() -> Reply:
        if len(endpoint.requests) == 1:
            time.sleep(1)
        return 200, {}, json.dumps(GOOD).encode()

    endpoint.reply = slow_once
    assert _seat(endpoint.client(timeout=0.2).evaluate(_one("task"))).choice == "b"
    assert len(endpoint.requests) == 2


def test_decision_keys_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    path = tmp_path / "decision-keys.json"
    assert read_decision_key("gemini") is None
    path.write_text(json.dumps({"version": 1, "keys": {"gemini": f"  {KEY}\n", "other": "o"}}))
    assert read_decision_key("gemini") == KEY and read_decision_key("missing") is None
    path.write_text(json.dumps({"version": 1, "keys": {"gemini": " "}}))
    assert read_decision_key("gemini") is None
    path.write_text(json.dumps({"version": 1}))
    with pytest.raises(DecisionKeysFileError, match="Invalid decision-keys.json"):
        read_decision_key("gemini")
    for content in (
        "{" + KEY,
        json.dumps({"version": 2, "keys": {"gemini": KEY}}),
        json.dumps({"version": 1, "keys": {"gemini": KEY, "bad": 7}}),
        json.dumps({"version": True, "keys": {"gemini": KEY}}),
        json.dumps([KEY]),
    ):
        path.write_text(content)
        with pytest.raises(DecisionKeysFileError) as raised:
            read_decision_key("gemini")
        assert KEY not in str(raised.value)


@pytest.mark.parametrize(
    "key", [f"{KEY}\nX-Evil: 1", f"{KEY}\r\nmore", "AIza secret", "AIza\tsecret", "密钥AIza"]
)
def test_a_key_that_is_not_visible_ascii_is_a_config_error_that_never_quotes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    (tmp_path / "decision-keys.json").write_text(
        json.dumps({"version": 1, "keys": {"gemini": key}})
    )
    with pytest.raises(DecisionKeysFileError) as raised:
        read_decision_key("gemini")
    text = str(raised.value)
    assert "decision-keys.json" in text and "not allowed" in text
    assert not any(part in text for part in ("AIza", "secret", "Evil", "more", "密钥"))


def test_a_key_with_a_line_break_given_to_the_client_fails_without_quoting_it(
    endpoint: _Endpoint,
) -> None:
    client = GeminiDecisionClient(f"{KEY}\nX-Evil: 1", endpoint.url, 5)
    for request in (_one("task"), _many(("task", CANDIDATES))):
        with pytest.raises(DecisionError) as raised:
            client.evaluate(request)
        assert raised.value.code == "network"
        assert not any(part in raised.value.message for part in ("AIza", "Evil", "secret"))
        assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert endpoint.requests == []


@pytest.mark.parametrize(
    "confidence",
    ["1" + "0" * 400, "NaN", "Infinity", "-Infinity", "true", '"high"', "1e300", "1.01", "-0.01"],
)
def test_a_confidence_or_probability_that_is_not_a_number_from_0_to_1_is_a_bad_response(
    endpoint: _Endpoint, confidence: str
) -> None:
    def reply(answer: str) -> Callable[[], Reply]:
        return lambda: (200, {}, f'{{"answers": {{"seat": {answer}, "seat1": {answer}}}}}'.encode())

    for answer in (
        f'{{"choice": "a", "confidence": {confidence}}}',
        f'{{"choice": "a", "probabilities": {{"a": {confidence}}}}}',
    ):
        endpoint.reply = reply(answer)
        for request, key in ((_one("task"), "seat"), (_many(("task", CANDIDATES)), "seat1")):
            found = endpoint.client().evaluate(request)[key]
            assert isinstance(found, DecisionError) and found.code == "bad_response"
    # Both ends of the range are numbers it takes.
    endpoint.reply = reply('{"choice": "a", "probabilities": {"a": 1}, "confidence": 0}')
    found = _seat(endpoint.client().evaluate(_one("task")))
    assert (found.probabilities, found.confidence) == ({"a": 1.0}, 0.0)


def test_a_deeply_nested_reply_is_a_bad_response(endpoint: _Endpoint) -> None:
    nested = "[" * 100_000
    endpoint.reply = lambda: (200, {}, nested.encode())
    for request in (_one("task"), _many(("task", CANDIDATES))):
        with pytest.raises(DecisionError) as raised:
            endpoint.client().evaluate(request)
        assert raised.value.code == "bad_response"
    # The same inside an error body only changes what the message says.
    endpoint.reply = lambda: (429, {}, nested.encode())
    with pytest.raises(DecisionError) as raised:
        endpoint.client().evaluate(_one("task"))
    assert raised.value.code == "rate_limited"


def test_loopback_calls_bypass_configured_http_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentnave.decision_systemone import SystemOneDecisionClient

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    found = _Endpoint()
    try:
        client = SystemOneDecisionClient(found.url, "qwen3:0.6b", api_key=None, timeout=5)
        assert _seat(client.evaluate(_one("task"))).choice == "b"
        assert len(found.requests) == 1
        assert "authorization" not in found.requests[0][1]
    finally:
        found.server.shutdown()
        found.server.server_close()


def test_systemone_client_single_batch_omitted_probabilities_and_errors(
    endpoint: _Endpoint,
) -> None:
    from agentnave.decision_systemone import (
        OPENROUTER_ENDPOINT,
        TYPESAFE_ENDPOINT,
        SystemOneDecisionClient,
        build_request,
        resolve_systemone_endpoint,
    )

    assert TYPESAFE_ENDPOINT == "https://api.typesafe.ai/v1/systemone"
    assert OPENROUTER_ENDPOINT == "https://openrouter.ai/api/v1/systemone"
    assert resolve_systemone_endpoint("http://127.0.0.1:9000") == (
        "http://127.0.0.1:9000/v1/systemone"
    )
    assert resolve_systemone_endpoint("http://127.0.0.1:9000/") == (
        "http://127.0.0.1:9000/v1/systemone"
    )
    assert resolve_systemone_endpoint("https://host.test/v1") == "https://host.test/v1/systemone"
    assert (
        resolve_systemone_endpoint("https://host.test/v1beta/")
        == "https://host.test/v1beta/systemone"
    )
    assert (
        resolve_systemone_endpoint("https://host.test/api/v1/systemone/")
        == "https://host.test/api/v1/systemone"
    )

    # Omitted probabilities (e.g. OpenRouter models) and null probabilities are tolerated.
    endpoint.reply = lambda: (200, {}, json.dumps({"answers": {"seat": {"choice": "a"}}}).encode())
    client = SystemOneDecisionClient(endpoint.url, "liquid/d1.2-ultra", api_key="or-secret")
    assert client.evaluate(_one("Task: one")) == {"seat": ChoiceAnswer("a", {}, None)}
    [(path, headers, body)] = endpoint.requests
    assert path == "/v1beta/decisions"
    assert headers["authorization"] == "Bearer or-secret"
    assert headers["content-type"] == "application/json"
    assert body == build_request("liquid/d1.2-ultra", _one("Task: one"))
    assert "state" in body and "input" not in body

    endpoint.reply = lambda: (
        200,
        {},
        json.dumps({"answers": {"seat": {"choice": "b", "probabilities": None}}}).encode(),
    )
    assert client.evaluate(_one("Task: two")) == {"seat": ChoiceAnswer("b", {}, None)}

    # Batch request with partial failure.
    other = {"c": "role c", "d": "role d"}
    request = _many(("One", CANDIDATES), ("Two", other))
    endpoint.reply = lambda: (
        200,
        {},
        json.dumps(
            {
                "answers": {
                    "seat1": {"choice": "z"},
                    "seat2": {"choice": "c", "probabilities": {"c": 0.9}, "confidence": 0.9},
                }
            }
        ).encode(),
    )
    found = client.evaluate(request)
    assert isinstance(found["seat1"], DecisionError) and found["seat1"].code == "bad_response"
    assert found["seat2"] == ChoiceAnswer("c", {"c": 0.9}, 0.9)
    assert endpoint.requests[-1][2] == build_request("liquid/d1.2-ultra", request)

    # A plain-string error body and secret scrubbing (400 with "api key" is rejected, not Google auth).
    endpoint.reply = lambda: (400, {}, json.dumps({"error": "bad api key or-secret"}).encode())
    with pytest.raises(DecisionError) as err400:
        client.evaluate(_one("task"))
    assert err400.value.code == "rejected"
    assert "or-secret" not in err400.value.message and "***" in err400.value.message


def test_openai_decisions_client_arrays_refusal_probabilities_and_batch(
    endpoint: _Endpoint,
) -> None:
    from agentnave.decision_openai import (
        ENDPOINT as OPENAI_ENDPOINT,
    )
    from agentnave.decision_openai import (
        OpenAIDecisionClient,
        build_request,
        parse_response,
    )
    from agentnave.decision_sources import OPENAI_MODEL

    assert OPENAI_ENDPOINT == "https://api.openai.com/v1/decisions"
    assert OPENAI_MODEL == "gpt-6-luna"

    client = OpenAIDecisionClient("sk-openai-secret", endpoint=endpoint.url, timeout=5)
    endpoint.reply = lambda: (
        200,
        {},
        json.dumps(
            {
                "answers": [
                    {
                        "type": "choice",
                        "name": "seat",
                        "choice": "b",
                        "probabilities": [
                            {"value": "a", "probability": 0.2},
                            {"value": "b", "probability": 0.8},
                        ],
                        "confidence": 0.85,
                    }
                ]
            }
        ).encode(),
    )
    assert client.evaluate(_one("Task: fix")) == {
        "seat": ChoiceAnswer("b", {"a": 0.2, "b": 0.8}, 0.85)
    }
    [(_, headers, body)] = endpoint.requests
    assert headers["authorization"] == "Bearer sk-openai-secret"
    assert body == build_request(_one("Task: fix"))
    assert body["questions"][0]["choices"] == [
        {"value": "a", "description": CANDIDATES["a"]},
        {"value": "b", "description": CANDIDATES["b"]},
    ]

    # Positional fallback when name is omitted, and missing probabilities allowed.
    assert parse_response({"answers": [{"choice": "a"}]}, _one("t")) == {
        "seat": ChoiceAnswer("a", {}, None)
    }

    # Refusal and invalid probability items fail the question.
    bad_bodies: list[object] = [
        {"answers": [{"name": "seat", "type": "refusal", "refusal": "cannot decide"}]},
        {"answers": [{"name": "other", "choice": "a"}]},
        {"answers": [{"name": "seat", "choice": "a", "probabilities": {"a": 0.5}}]},
        {"answers": [{"name": "seat", "choice": "a", "probabilities": [{"value": "a"}]}]},
        {
            "answers": [
                {
                    "name": "seat",
                    "choice": "a",
                    "probabilities": [{"value": "a", "probability": float("nan")}],
                }
            ]
        },
        {
            "answers": [
                {
                    "name": "seat",
                    "choice": "a",
                    "probabilities": [{"value": "a", "probability": 1.5}],
                }
            ]
        },
    ]
    for bad in bad_bodies:
        found = parse_response(bad, _one("t"))["seat"]
        assert isinstance(found, DecisionError) and found.code == "bad_response"
    with pytest.raises(DecisionError) as raised:
        parse_response({"answers": {}}, _one("t"))
    assert raised.value.code == "bad_response"

    # Batch matches by name even out of order; refusal/missing fails only its slot.
    other = {"c": "role c", "d": "role d"}
    request = _many(("One", CANDIDATES), ("Two", other))
    endpoint.reply = lambda: (
        200,
        {},
        json.dumps(
            {
                "answers": [
                    {
                        "name": "seat2",
                        "choice": "c",
                        "probabilities": [{"value": "c", "probability": 1.0}],
                    },
                    {"name": "seat1", "type": "refusal"},
                ]
            }
        ).encode(),
    )
    found = client.evaluate(request)
    assert isinstance(found["seat1"], DecisionError) and found["seat1"].code == "bad_response"
    assert found["seat2"] == ChoiceAnswer("c", {"c": 1.0}, None)
    assert endpoint.requests[-1][2] == build_request(request)

    # Positional fallback in batch when names are omitted.
    assert parse_response({"answers": [{"choice": "a"}, {"choice": "c"}]}, request) == {
        "seat1": ChoiceAnswer("a"),
        "seat2": ChoiceAnswer("c"),
    }


def test_openai_predicate_and_score_questions() -> None:
    from agentnave.decision_openai import build_request, parse_response

    assert build_request(MIXED)["questions"] == [
        {
            "type": "predicate",
            "name": "is_defect",
            "instructions": "Is the customer reporting a product defect?",
        },
        {
            "type": "score",
            "name": "severity",
            "instructions": "How severe is this issue for the user?",
            "levels": [{"label": level} for level in LEVELS],
        },
    ]
    # Answers as the Decisions API reference documents them.
    reply = {
        "model": "gpt-6-luna",
        "answers": [
            {"type": "predicate", "name": "is_defect", "probability": 0.95, "confidence": 0.6},
            {
                "type": "score",
                "name": "severity",
                "score": 1.12,
                "probabilities": [
                    {"value": 0, "label": LEVELS[0], "probability": 0.03},
                    {"value": 1, "label": LEVELS[1], "probability": 0.83},
                    {"value": 2, "label": LEVELS[2], "probability": 0.15},
                ],
                "confidence": 0.83,
            },
        ],
        "usage": {"input_tokens": 50, "output_tokens": 0, "total_tokens": 50},
    }
    assert parse_response(reply, MIXED) == {
        "is_defect": YesNoAnswer(0.95, 0.6),
        "severity": ScoreAnswer(1.12, {0: 0.03, 1: 0.83, 2: 0.15}, 0.83),
    }
    # A confidence or probability outside 0 to 1 fails only its own answer.
    for bad in (
        {"type": "predicate", "name": "is_defect", "probability": 0.95, "confidence": 1.2},
        {"type": "predicate", "name": "is_defect", "probability": 1.2},
    ):
        found = parse_response({"answers": [bad, {"name": "severity", "score": 1}]}, MIXED)
        assert isinstance(found["is_defect"], DecisionError), bad
        assert found["is_defect"].code == "bad_response"
        assert isinstance(found["severity"], ScoreAnswer)
    over = {
        "type": "score",
        "name": "severity",
        "score": 1,
        "probabilities": [{"value": 1, "probability": 1.5}],
    }
    found = parse_response({"answers": [{"name": "is_defect", "probability": 0.5}, over]}, MIXED)
    assert isinstance(found["severity"], DecisionError) and found["severity"].code == "bad_response"
    refused = {
        "answers": [
            {"type": "refusal", "name": "is_defect"},
            {"type": "score", "name": "severity", "score": 0.4},
        ]
    }
    found = parse_response(refused, MIXED)
    assert isinstance(found["is_defect"], DecisionError)
    assert found["severity"] == ScoreAnswer(0.4)


def _echo_noul(document: Any) -> Reply:
    answers = {key: {"type": "noul", "noul": 0.5} for key in document["questions"]}
    return 200, {}, json.dumps({"answers": answers}).encode()


def test_more_questions_than_a_source_accepts_are_split_and_merged_by_key(
    endpoint: _Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.decision_engine import DecisionModelConfig, new_client
    from agentnave.decision_sources import CAPABILITIES, SourceCapabilities

    assert (CAPABILITIES["gemini"].max_questions, CAPABILITIES["openai"].max_questions) == (
        1000,
        400,
    )
    assert CAPABILITIES["perplexity"].max_questions is None
    # A small limit on the local test endpoint stands in for a source's published one.
    limit = 64
    monkeypatch.setitem(CAPABILITIES, "custom", SourceCapabilities(frozenset({"text"}), limit))
    base = f"http://127.0.0.1:{endpoint.server.server_port}"
    client = new_client(DecisionModelConfig("custom", "nimble", base), "")
    keys = [f"q{index:03d}" for index in range(limit + 6)][::-1]
    request = DecisionRequest("one shared input", {key: YesNo(f"Is {key} so?") for key in keys})
    endpoint.respond = _echo_noul
    found = client.evaluate(request)
    assert list(found) == keys and all(answer == YesNoAnswer(0.5) for answer in found.values())
    assert [len(body["questions"]) for _, _, body in endpoint.requests] == [limit, 6]
    assert {body["state"] for _, _, body in endpoint.requests} == {"one shared input"}
    assert [path for path, _, _ in endpoint.requests] == ["/v1/systemone"] * 2
    # Any failed part fails the whole call.
    calls = len(endpoint.requests)
    endpoint.respond = lambda document: (
        _echo_noul(document) if len(endpoint.requests) == calls + 1 else _error(500, "boom")()
    )
    with pytest.raises(DecisionError) as raised:
        client.evaluate(request)
    assert raised.value.code == "rejected"


def test_perplexity_uses_the_decisions_api(
    endpoint: _Endpoint, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave import decision_engine
    from agentnave.decision_engine import DecisionModelConfig, client_for_config
    from agentnave.decision_sources import DECISION_DEFAULT_MODELS
    from agentnave.decision_systemone import PERPLEXITY_ENDPOINT, SystemOneDecisionClient
    from agentnave.orchestration_roles import DecisionModelFile

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))
    assert PERPLEXITY_ENDPOINT == "https://api.perplexity.ai/v1/decisions"
    assert DECISION_DEFAULT_MODELS["perplexity"] == "pplx-decider-v1.3"

    # The file: Perplexity takes no address.
    hosted = DecisionModelFile.model_validate({"version": 1, "decision_provider": "perplexity"})
    assert (hosted.decision_model, hosted.decision_base_url) == ("pplx-decider-v1.3", None)
    with pytest.raises(ValueError):
        DecisionModelFile.model_validate(
            {
                "version": 1,
                "decision_provider": "perplexity",
                "decision_base_url": "https://api.perplexity.ai",
            }
        )

    # Key rule: Perplexity needs a key.
    (tmp_path / "decision-keys.json").write_text(json.dumps({"version": 1, "keys": {}}))
    with pytest.raises(DecisionError) as missing:
        client_for_config(DecisionModelConfig("perplexity", "pplx-decider-v1.3"))
    assert missing.value.code == "no_key"
    created: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def record(*args: object, **kwargs: object) -> SystemOneDecisionClient:
        created.append((args, kwargs))
        return SystemOneDecisionClient(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(decision_engine, "SystemOneDecisionClient", record)
    (tmp_path / "decision-keys.json").write_text(
        json.dumps({"version": 1, "keys": {"perplexity": "pplx-secret"}})
    )
    client_for_config(DecisionModelConfig("perplexity", "pplx-decider-v1.3"))
    assert created[-1] == (
        (PERPLEXITY_ENDPOINT, "pplx-decider-v1.3"),
        {"api_key": "pplx-secret"},
    )

    # Wire format: state, keyed questions and the key as a bearer token.
    monkeypatch.setattr(decision_engine, "PERPLEXITY_ENDPOINT", endpoint.url)
    client = client_for_config(DecisionModelConfig("perplexity", "pplx-decider-v1.3"))
    endpoint.reply = lambda: (
        200,
        {},
        json.dumps(
            {
                "model": "pplx-decider-v1.3",
                "answers": {
                    "is_defect": {"type": "noul", "noul": 0.2},
                    "severity": {
                        "type": "score",
                        "score": 0.9,
                        "confidence": 0.4,
                        "legend": {"0": LEVELS[0], "1": LEVELS[1], "2": LEVELS[2]},
                        "probabilities": {"0": 0.3, "1": 0.5, "2": 0.2},
                    },
                },
                "usage": {"input_tokens": 80, "output_tokens": 0},
            }
        ).encode(),
    )
    assert client.evaluate(MIXED) == {
        "is_defect": YesNoAnswer(0.2),
        "severity": ScoreAnswer(0.9, {0: 0.3, 1: 0.5, 2: 0.2}, 0.4),
    }
    [(path, headers, body)] = endpoint.requests
    assert path == "/v1beta/decisions" and headers["authorization"] == "Bearer pplx-secret"
    assert body["model"] == "pplx-decider-v1.3" and body["state"] == MIXED.input
    assert set(body["questions"]) == {"is_defect", "severity"}


def test_client_for_config_key_policies_across_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentnave.decision_engine import DecisionModelConfig, client_for_config

    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path))

    # custom reports config_error when decision-keys.json is broken, but works when missing.
    (tmp_path / "decision-keys.json").write_text("{broken")
    with pytest.raises(DecisionError) as custom_broken:
        client_for_config(DecisionModelConfig("custom", "m", "https://example.com"))
    assert custom_broken.value.code == "config_error"

    (tmp_path / "decision-keys.json").unlink()
    client_for_config(DecisionModelConfig("custom", "m", "https://example.com"))

    for provider, model in (
        ("gemini", "gemini-decision-1"),
        ("openai", "gpt-6-luna"),
        ("typesafe", "jev-latest"),
        ("openrouter", "liquid/d1.2-ultra"),
        ("perplexity", "pplx-decider-v1.3"),
    ):
        with pytest.raises(DecisionError) as missing:
            client_for_config(DecisionModelConfig(provider, model, None))  # type: ignore[arg-type]
        assert missing.value.code == "no_key"

    (tmp_path / "decision-keys.json").write_text(
        json.dumps(
            {
                "version": 1,
                "keys": {
                    "gemini": "g-key",
                    "openai": "o-key",
                    "typesafe": "t-key",
                    "openrouter": "r-key",
                    "custom": "c-key",
                },
            }
        )
    )
    for config in (
        DecisionModelConfig("gemini", "gemini-decision-1"),
        DecisionModelConfig("openai", "gpt-6-luna"),
        DecisionModelConfig("typesafe", "jev-latest"),
        DecisionModelConfig("openrouter", "liquid/d1.2-ultra"),
        DecisionModelConfig("custom", "m", "https://example.com"),
    ):
        assert callable(client_for_config(config).evaluate)


def test_resolve_systemone_endpoint_never_matches_host_suffix() -> None:
    from agentnave.decision_systemone import resolve_systemone_endpoint

    assert resolve_systemone_endpoint("https://systemone") == "https://systemone/v1/systemone"
    assert resolve_systemone_endpoint("https://v1") == "https://v1/v1/systemone"
    assert (
        resolve_systemone_endpoint("https://example.com/v1beta/")
        == "https://example.com/v1beta/systemone"
    )
    assert (
        resolve_systemone_endpoint("https://example.com/custom/systemone")
        == "https://example.com/custom/systemone"
    )


def test_truncated_http_200_body_triggers_single_network_retry() -> None:
    import socket
    import threading

    from agentnave.decision_systemone import SystemOneDecisionClient

    attempts = 0
    done = threading.Event()
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port = server.getsockname()[1]

    def serve() -> None:
        nonlocal attempts
        while not done.is_set():
            server.settimeout(0.2)
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            with conn, conn.makefile("rb") as request:
                # Closing with any of the request unread resets the connection on Windows.
                length = 0
                while line := request.readline().strip():
                    name, _, value = line.partition(b":")
                    if name.lower() == b"content-length":
                        length = int(value)
                request.read(length)
                attempts += 1
                if attempts == 1:
                    # Declare full length, send truncated JSON, and close socket.
                    conn.sendall(
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: application/json\r\n"
                        b"Content-Length: 200\r\n\r\n"
                        b'{"answers":{"seat":{"cho'
                    )
                else:
                    body = json.dumps({"answers": {"seat": {"choice": "a"}}}).encode()
                    conn.sendall(
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: application/json\r\n"
                        + f"Content-Length: {len(body)}\r\n\r\n".encode()
                        + body
                    )

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        client = SystemOneDecisionClient(
            endpoint=f"http://127.0.0.1:{port}/v1/systemone", model="m", timeout=5
        )
        assert client.evaluate(_one("Task")) == {"seat": ChoiceAnswer("a", {}, None)}
        assert attempts == 2
    finally:
        done.set()
        thread.join(timeout=2)
        server.close()


# --- Gemini Files API uploads (audio, video, PDF) ---


@pytest.fixture
def files_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGeminiFiles]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    found = FakeGeminiFiles()
    yield found
    found.close()


def _files(api: FakeGeminiFiles, **options: Any) -> GeminiFiles:
    return GeminiFiles(FILES_KEY, api.base, timeout=5, poll_interval=0.01, **options)


def _upload(api: FakeGeminiFiles, tmp_path: Path, data: bytes, **options: Any) -> Any:
    source = tmp_path / "clip.bin"
    source.write_bytes(data)
    fd = os.open(source, os.O_RDONLY)
    try:
        return _files(api, **options).upload(fd, len(data), "video/mp4", cancel=threading.Event())
    finally:
        os.close(fd)


def test_resumable_upload_sends_documented_headers_and_chunks(
    files_api: FakeGeminiFiles, tmp_path: Path
) -> None:
    data = b"0123456789"
    uploaded = _upload(files_api, tmp_path, data, chunk_bytes=4)
    assert uploaded.name == "files/f1" and uploaded.state == "PROCESSING"
    [start, *chunks] = files_api.calls("POST", "/upload/v1beta/files")
    _method, path, headers, body = start
    assert path == "/upload/v1beta/files"
    assert headers["x-goog-upload-protocol"] == "resumable"
    assert headers["x-goog-upload-command"] == "start"
    assert headers["x-goog-upload-header-content-length"] == "10"
    assert headers["x-goog-upload-header-content-type"] == "video/mp4"
    assert headers["content-type"] == "application/json"
    assert headers["x-goog-api-key"] == FILES_KEY
    assert json.loads(body) == {"file": {"display_name": "agentnave-score"}}
    assert [
        (h["x-goog-upload-command"], h["x-goog-upload-offset"]) for _m, _p, h, _b in chunks
    ] == [
        ("upload", "0"),
        ("upload", "4"),
        ("upload, finalize", "8"),
    ]
    assert b"".join(one[3] for one in chunks) == data
    assert all(len(one[3]) <= 4 for one in chunks)


def test_processing_files_are_polled_until_active_then_deleted(
    files_api: FakeGeminiFiles, tmp_path: Path
) -> None:
    files_api.states = ["PROCESSING", "PROCESSING", "ACTIVE"]
    uploaded = _upload(files_api, tmp_path, b"data")
    active = _files(files_api).wait_active(uploaded, cancel=threading.Event())
    assert active.state == "ACTIVE" and active.uri.endswith("/v1beta/files/f1")
    assert [path for _m, path, _h, _b in files_api.calls("GET")] == ["/v1beta/files/f1"] * 2
    _files(files_api).delete(active.name)
    assert files_api.deleted() == ["files/f1"]


def test_failed_processing_and_poll_timeout_are_errors(
    files_api: FakeGeminiFiles, tmp_path: Path
) -> None:
    files_api.states = ["PROCESSING", "FAILED"]
    files_api.error_message = "unsupported codec"
    uploaded = _upload(files_api, tmp_path, b"data")
    with pytest.raises(DecisionError) as failed:
        _files(files_api).wait_active(uploaded, cancel=threading.Event())
    assert failed.value.code == "rejected" and "unsupported codec" in failed.value.message

    files_api.states = ["PROCESSING"]
    uploaded = _upload(files_api, tmp_path, b"data")
    with pytest.raises(DecisionError) as slow:
        _files(files_api, processing_timeout=0.05).wait_active(uploaded, cancel=threading.Event())
    assert slow.value.code == "network" and "processing" in slow.value.message

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(UploadCancelled):
        _files(files_api).wait_active(uploaded, cancel=cancel)


def test_an_upload_url_on_another_host_is_refused(
    files_api: FakeGeminiFiles, tmp_path: Path
) -> None:
    for other in (
        "https://evil.example/upload/v1beta/files?upload_id=x",
        f"http://localhost:{files_api.server.server_port}/upload",
        f"http://user@127.0.0.1:{files_api.server.server_port}/upload",
    ):
        files_api.upload_url = other
        with pytest.raises(DecisionError) as refused:
            _upload(files_api, tmp_path, b"data")
        assert refused.value.code == "bad_response" and FILES_KEY not in refused.value.message
    # Only the start requests went out; no bytes were sent anywhere.
    assert all(h["x-goog-upload-command"] == "start" for *_rest, h, _b in files_api.calls("POST"))


def test_a_cancelled_upload_stops_before_sending_more_chunks(
    files_api: FakeGeminiFiles, tmp_path: Path
) -> None:
    source = tmp_path / "clip.bin"
    source.write_bytes(b"x" * 10)
    cancel = threading.Event()
    cancel.set()
    fd = os.open(source, os.O_RDONLY)
    try:
        with pytest.raises(UploadCancelled):
            _files(files_api, chunk_bytes=4).upload(fd, 10, "video/mp4", cancel=cancel)
    finally:
        os.close(fd)
    assert len(files_api.calls("POST", "/upload/v1beta/files")) == 1


def test_uploaded_files_go_to_decisions_by_uri_and_only_gemini_takes_them(
    files_api: FakeGeminiFiles,
) -> None:
    request = DecisionRequest(
        FileInput(
            "pdf", "https://generativelanguage.googleapis.com/v1beta/files/f1", "application/pdf"
        ),
        {"ok": YesNo("Is it ok?")},
    )
    assert build_request(request)["input"] == [
        {
            "type": "document",
            "uri": "https://generativelanguage.googleapis.com/v1beta/files/f1",
            "mime_type": "application/pdf",
        }
    ]
    client = GeminiDecisionClient(FILES_KEY, f"{files_api.base}/v1beta/decisions", 5)
    answers = client.evaluate(
        DecisionRequest(FileInput("video", "uri://f2", "video/mp4"), {"ok": YesNo("ok?")})
    )
    assert answers == {"ok": YesNoAnswer(0.9, 0.9)}
    [body] = files_api.decision_bodies()
    assert body["input"] == [{"type": "video", "uri": "uri://f2", "mime_type": "video/mp4"}]
    with pytest.raises(DecisionError, match="audio, video or PDF"):
        openai_build_request(request)
    with pytest.raises(DecisionError, match="audio, video or PDF"):
        systemone_build_request("jev-latest", request, image_mode="typesafe_assets")


def test_a_file_that_shrinks_while_uploading_is_never_sent_short(
    files_api: FakeGeminiFiles, tmp_path: Path
) -> None:
    source = tmp_path / "clip.bin"
    source.write_bytes(b"x" * 6)  # 10 bytes were checked; 6 remain when uploading
    fd = os.open(source, os.O_RDONLY)
    try:
        with pytest.raises(DecisionError, match="changed size"):
            _files(files_api, chunk_bytes=4).upload(fd, 10, "video/mp4", cancel=threading.Event())
    finally:
        os.close(fd)
    chunks = files_api.calls("POST", "/upload/v1beta/files?")
    assert [len(body) for *_rest, body in chunks] == [4]


def test_a_broken_finalize_that_names_a_file_deletes_it(
    files_api: FakeGeminiFiles, tmp_path: Path
) -> None:
    files_api.finalize_status = "active"
    with pytest.raises(DecisionError, match="did not finalize"):
        _upload(files_api, tmp_path, b"data")
    assert files_api.deleted() == ["files/f1"]
