"""The decision engine: one client per configured source, with its key rules and its published
request limits (ADR-0149).

The source and model come from decision-seats.json, the keys from decision-keys.json. A request
with more questions than the source accepts is split into requests of the same input, merged
back by key; any failed part fails the whole call. Callers such as seat recommendation build
their own requests and map DecisionError codes to their own.
"""

from __future__ import annotations

from dataclasses import dataclass

from agentnave.decision_gemini import GeminiDecisionClient
from agentnave.decision_model import (
    Answers,
    DecisionClient,
    DecisionError,
    DecisionKeysFileError,
    DecisionRequest,
    read_decision_key,
)
from agentnave.decision_openai import OpenAIDecisionClient
from agentnave.decision_sources import (
    CAPABILITIES,
    DEFAULT_BASE_URLS,
    DEFAULT_DECISION_PROVIDER,
    GEMINI_MODEL,
    NO_KEY_PROVIDERS,
    OPTIONAL_KEY_PROVIDERS,
    DecisionProvider,
)
from agentnave.decision_systemone import (
    OPENROUTER_ENDPOINT,
    PERPLEXITY_ENDPOINT,
    TYPESAFE_ENDPOINT,
    SystemOneDecisionClient,
    resolve_decisions_endpoint,
    resolve_systemone_endpoint,
)
from agentnave.orchestration_roles import DecisionSeatsFile


@dataclass(frozen=True)
class DecisionModelConfig:
    """Resolved decision provider, model, and optional base URL from decision-seats.json."""

    provider: DecisionProvider = DEFAULT_DECISION_PROVIDER
    model: str = GEMINI_MODEL
    base_url: str | None = None


def decision_config(document: DecisionSeatsFile | None) -> DecisionModelConfig:
    """Extract DecisionModelConfig from a validated DecisionSeatsFile (or defaults when missing)."""
    if document is None:
        return DecisionModelConfig()
    return DecisionModelConfig(
        provider=document.decision_provider,
        model=document.decision_model,
        base_url=document.decision_base_url,
    )


class _Split:
    """Sends a request with more questions than the source accepts as several, in key order."""

    def __init__(self, inner: DecisionClient, max_questions: int) -> None:
        self._inner = inner
        self._max = max_questions

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        keys = list(request.questions)
        if len(keys) <= self._max:
            return self._inner.evaluate(request, timeout=timeout)
        answers: Answers = {}
        for start in range(0, len(keys), self._max):
            part = DecisionRequest(
                request.input,
                {key: request.questions[key] for key in keys[start : start + self._max]},
            )
            answers.update(self._inner.evaluate(part, timeout=timeout))
        return {key: answers[key] for key in keys}


def _protocol_client(config: DecisionModelConfig, api_key: str) -> DecisionClient:
    base_url = config.base_url or DEFAULT_BASE_URLS.get(config.provider, "")
    if config.provider == "gemini":
        return GeminiDecisionClient(api_key)
    if config.provider == "openai":
        return OpenAIDecisionClient(api_key, model=config.model)
    if config.provider == "typesafe":
        return SystemOneDecisionClient(TYPESAFE_ENDPOINT, config.model, api_key=api_key)
    if config.provider == "openrouter":
        return SystemOneDecisionClient(OPENROUTER_ENDPOINT, config.model, api_key=api_key)
    if config.provider == "perplexity":
        return SystemOneDecisionClient(PERPLEXITY_ENDPOINT, config.model, api_key=api_key)
    if config.provider == "perplexity_local":
        return SystemOneDecisionClient(
            resolve_decisions_endpoint(base_url), config.model, api_key=None
        )
    if config.provider == "ollama":
        return SystemOneDecisionClient(
            resolve_systemone_endpoint(base_url),
            config.model,
            api_key=None,
            max_request_bytes=CAPABILITIES["ollama"].max_request_bytes,
        )
    return SystemOneDecisionClient(
        resolve_systemone_endpoint(base_url), config.model, api_key=api_key
    )


def new_client(config: DecisionModelConfig, api_key: str) -> DecisionClient:
    """The one factory: the client for a decision source; an empty key means none is set."""
    client = _protocol_client(config, api_key)
    limit = CAPABILITIES[config.provider].max_questions
    return client if limit is None else _Split(client, limit)


def resolve_key(provider: DecisionProvider, model: str) -> str | None:
    """The source's API key under its key rule; config_error and no_key raise DecisionError."""
    if provider in NO_KEY_PROVIDERS:
        return None
    try:
        key = read_decision_key(provider)
    except DecisionKeysFileError as exc:
        raise DecisionError("config_error", str(exc)) from exc
    if key is None and provider not in OPTIONAL_KEY_PROVIDERS:
        raise DecisionError("no_key", f"No API key is set for {provider} ({model}).")
    return key


def client_for_config(config: DecisionModelConfig) -> DecisionClient:
    """Resolve the API key policy for config, then build its client."""
    return new_client(config, resolve_key(config.provider, config.model) or "")
