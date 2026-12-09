"""The keyed `state` decision client: System One (TypeSafe, OpenRouter, Ollama, custom endpoints)
and Perplexity's Decisions API, hosted or Decider for Mac (ADR-0123, ADR-0149)."""

from __future__ import annotations

import urllib.parse
from typing import Any

from agentnave.decision_http import (
    TIMEOUT_SECONDS,
    build_keyed_request,
    parse_keyed_response,
    post_json,
)
from agentnave.decision_model import Answers, DecisionRequest

TYPESAFE_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/systemone"
PERPLEXITY_ENDPOINT = "https://api.perplexity.ai/v1/decisions"


def _resolve(base_url: str, leaf: str) -> str:
    parsed = urllib.parse.urlsplit(base_url.strip())
    path = parsed.path.rstrip("/")
    if path.endswith(f"/{leaf}"):
        next_path = path
    elif path.endswith(("/v1", "/v1beta")):
        next_path = f"{path}/{leaf}"
    else:
        next_path = f"{path}/v1/{leaf}"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, next_path, "", ""))


def resolve_systemone_endpoint(base_url: str) -> str:
    """Resolve an Ollama or custom base URL to its System One POST endpoint (path only)."""
    return _resolve(base_url, "systemone")


def resolve_decisions_endpoint(base_url: str) -> str:
    """Resolve a Decider for Mac base URL to its /v1/decisions POST endpoint (path only)."""
    return _resolve(base_url, "decisions")


def build_request(model: str, request: DecisionRequest) -> dict[str, Any]:
    """state, and questions by key: noul, choice (criteria by option) or score (criteria list)."""
    return build_keyed_request(model, request, text_key="state")


def parse_response(body: object, request: DecisionRequest) -> Answers:
    """answers.<key> for each question; a missing, refused or unusable one fails only itself."""
    return parse_keyed_response(body, request)


class SystemOneDecisionClient:
    """POST client with optional Bearer auth; max_request_bytes is the source's published limit."""

    def __init__(
        self,
        endpoint: str,
        model: str,
        api_key: str | None = None,
        timeout: float = TIMEOUT_SECONDS,
        max_request_bytes: int | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._model = model
        self._key = api_key or None
        self._timeout = timeout
        self._max_request_bytes = max_request_bytes

    def _headers(self) -> dict[str, str]:
        headers = {"content-type": "application/json"}
        if self._key:
            headers["authorization"] = f"Bearer {self._key}"
        return headers

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        body = post_json(
            self._endpoint,
            build_request(self._model, request),
            self._headers(),
            timeout=self._timeout if timeout is None else timeout,
            api_key=self._key,
            max_request_bytes=self._max_request_bytes,
        )
        return parse_response(body, request)
