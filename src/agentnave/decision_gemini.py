"""Gemini Decision 1: the default decision source (ADR-0087, ADR-0149)."""

from __future__ import annotations

from typing import Any

from agentnave.decision_http import (
    TIMEOUT_SECONDS,
    build_keyed_request,
    parse_keyed_response,
    post_json,
)
from agentnave.decision_model import Answers, DecisionRequest
from agentnave.decision_sources import GEMINI_MODEL

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"


def build_request(request: DecisionRequest) -> dict[str, Any]:
    """input, and questions by key: noul, choice (criteria by option) or score (criteria list)."""
    return build_keyed_request(GEMINI_MODEL, request, text_key="input")


def parse_response(body: object, request: DecisionRequest) -> Answers:
    """answers.<key> for each question; a missing or unusable one fails only itself."""
    return parse_keyed_response(body, request)


class GeminiDecisionClient:
    """One POST per request: stdlib only, no redirects, one retry after a network failure."""

    def __init__(
        self,
        api_key: str,
        endpoint: str = ENDPOINT,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self._key = api_key
        self._endpoint = endpoint
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"content-type": "application/json", "x-goog-api-key": self._key}

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        body = post_json(
            self._endpoint,
            build_request(request),
            self._headers(),
            timeout=self._timeout if timeout is None else timeout,
            api_key=self._key,
            auth_on_400_api_key=True,
        )
        return parse_response(body, request)
