"""The keyed `state` decision client: System One (TypeSafe, OpenRouter, custom endpoints) and
Perplexity's Decisions API (ADR-0123, ADR-0149)."""

from __future__ import annotations

import base64
import urllib.parse
from typing import Any, Literal

from agentnave.decision_http import (
    TIMEOUT_SECONDS,
    build_keyed_request,
    keyed_question,
    parse_keyed_response,
    post_json,
)
from agentnave.decision_model import (
    Answers,
    DecisionError,
    DecisionRequest,
    FileInput,
    ImageInput,
)

TYPESAFE_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/systemone"
PERPLEXITY_ENDPOINT = "https://api.perplexity.ai/v1/decisions"

type SystemOneImageMode = Literal["none", "typesafe_assets", "image_url"]
_TYPESAFE_FORMATS = {"image/png": "png", "image/jpeg": "jpeg"}


def resolve_systemone_endpoint(base_url: str) -> str:
    """Resolve a custom base URL to its System One POST endpoint (path only)."""
    parsed = urllib.parse.urlsplit(base_url.strip())
    path = parsed.path.rstrip("/")
    if path.endswith("/systemone"):
        next_path = path
    elif path.endswith(("/v1", "/v1beta")):
        next_path = f"{path}/systemone"
    else:
        next_path = f"{path}/v1/systemone"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, next_path, "", ""))


def build_request(
    model: str,
    request: DecisionRequest,
    *,
    image_mode: SystemOneImageMode = "none",
) -> dict[str, Any]:
    """state, and questions by key: noul, choice (criteria by option) or score (criteria list)."""
    if isinstance(request.input, FileInput):
        raise DecisionError(
            "rejected", "This System One endpoint does not accept audio, video or PDF files."
        )
    if not isinstance(request.input, ImageInput):
        return build_keyed_request(model, request, text_key="state")
    questions = {key: keyed_question(one) for key, one in request.questions.items()}
    encoded = base64.b64encode(request.input.data).decode("ascii")
    if image_mode == "typesafe_assets":
        fmt = _TYPESAFE_FORMATS.get(request.input.mime_type)
        if fmt is None:
            raise DecisionError(
                "rejected",
                f"TypeSafe supports only PNG and JPEG images, got {request.input.mime_type}.",
            )
        state: dict[str, Any] = {"image": "img_0"}
        if request.input.text:
            state["text"] = request.input.text
        return {
            "model": model,
            "state": state,
            "assets": {"img_0": {"type": "image", "format": fmt, "data_base64": encoded}},
            "questions": questions,
        }
    if image_mode == "image_url":
        parts: list[Any] = []
        if request.input.text:
            parts.append(request.input.text)
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{request.input.mime_type};base64,{encoded}"},
            }
        )
        return {"model": model, "state": parts, "questions": questions}
    raise DecisionError("rejected", "This System One endpoint does not accept image inputs.")


def parse_response(body: object, request: DecisionRequest) -> Answers:
    """answers.<key> for each question; a missing, refused or unusable one fails only itself."""
    return parse_keyed_response(body, request)


def _default_image_mode(endpoint: str) -> SystemOneImageMode:
    if endpoint == TYPESAFE_ENDPOINT:
        return "typesafe_assets"
    if endpoint in (OPENROUTER_ENDPOINT, PERPLEXITY_ENDPOINT):
        return "image_url"
    return "none"


class SystemOneDecisionClient:
    """POST client with optional Bearer auth."""

    def __init__(
        self,
        endpoint: str,
        model: str,
        api_key: str | None = None,
        timeout: float = TIMEOUT_SECONDS,
        image_mode: SystemOneImageMode | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._model = model
        self._key = api_key or None
        self._timeout = timeout
        self._image_mode: SystemOneImageMode = (
            _default_image_mode(endpoint) if image_mode is None else image_mode
        )

    @property
    def image_mode(self) -> SystemOneImageMode:
        return self._image_mode

    def _headers(self, *, has_image: bool = False) -> dict[str, str]:
        headers = {"content-type": "application/json"}
        if self._key:
            headers["authorization"] = f"Bearer {self._key}"
        if has_image and self._image_mode == "typesafe_assets":
            headers["TypeSafe-Danger-Zone-Images"] = "true"
        return headers

    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        has_image = isinstance(request.input, ImageInput)
        body = post_json(
            self._endpoint,
            build_request(self._model, request, image_mode=self._image_mode),
            self._headers(has_image=has_image),
            timeout=self._timeout if timeout is None else timeout,
            api_key=self._key,
        )
        return parse_response(body, request)
