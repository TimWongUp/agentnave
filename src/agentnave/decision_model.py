"""The decision engine's request and answer types, and its App-written API keys (ADR-0149).

A request is one shared input and named questions of three kinds: yes/no, one choice among
options, and a score on ordered levels. Each question gets its own answer or its own
DecisionError; a failure of the request as a whole raises. Provider wire formats live in their
own implementation modules, and the source table in decision_sources.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol, cast

from agentnave.members import _repair, data_root  # pyright: ignore[reportPrivateUsage]

KEYS_FILE = "decision-keys.json"

type DecisionErrorCode = Literal[
    "config_error", "no_key", "network", "rate_limited", "auth", "rejected", "bad_response"
]

# Question keys every source accepts: Gemini's [A-Za-z0-9_-]{1,64}.
_QUESTION_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Options and levels every source accepts.
MAX_OPTIONS = 255
MAX_LEVELS = 10


class DecisionError(Exception):
    """The decision model could not answer; the message never holds the API key."""

    def __init__(self, code: DecisionErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: DecisionErrorCode = code
        self.message = message


class DecisionKeysFileError(ValueError):
    """decision-keys.json cannot be read or validated; messages never echo its content."""


@dataclass(frozen=True)
class YesNo:
    """How likely the answer to the instructions is yes."""

    instructions: str


@dataclass(frozen=True)
class Choice:
    """Which option (id to description) fits the instructions best."""

    instructions: str
    options: Mapping[str, str]

    def __post_init__(self) -> None:
        if not 2 <= len(self.options) <= MAX_OPTIONS:
            raise ValueError(f"a choice question takes 2 to {MAX_OPTIONS} options")


@dataclass(frozen=True)
class Score:
    """Where the input falls on ordered levels, lowest first; the score is a level index."""

    instructions: str
    levels: tuple[str, ...]

    def __post_init__(self) -> None:
        if not 2 <= len(self.levels) <= MAX_LEVELS or not all(self.levels):
            raise ValueError(f"a score question takes 2 to {MAX_LEVELS} non-empty levels")


type Question = YesNo | Choice | Score


@dataclass(frozen=True)
class ImageInput:
    """One local image encoded as raw bytes plus its verified MIME type (ADR-0149)."""

    data: bytes
    mime_type: str
    text: str | None = None

    def __post_init__(self) -> None:
        if not self.data:
            raise ValueError("image input data must not be empty")
        if not self.mime_type.startswith("image/"):
            raise ValueError(f"unsupported image MIME type {self.mime_type!r}")


@dataclass(frozen=True)
class FileInput:
    """One audio, video or PDF file already uploaded to the source, by URI (ADR-0149 §5)."""

    kind: Literal["audio", "video", "pdf"]
    uri: str
    mime_type: str

    def __post_init__(self) -> None:
        if not self.uri:
            raise ValueError("file input needs an uploaded file URI")


type DecisionInput = str | ImageInput | FileInput


@dataclass(frozen=True)
class DecisionRequest:
    """One shared input (text, local image or uploaded file) and the questions asked about it, by key."""

    input: DecisionInput
    questions: Mapping[str, Question]

    def __post_init__(self) -> None:
        if not self.questions:
            raise ValueError("a decision request needs at least one question")
        for key in self.questions:
            if not _QUESTION_KEY.fullmatch(key):
                raise ValueError(f"question key {key!r} must match [A-Za-z0-9_-]{{1,64}}")


@dataclass(frozen=True)
class YesNoAnswer:
    probability: float
    confidence: float | None = None


@dataclass(frozen=True)
class ChoiceAnswer:
    choice: str
    probabilities: Mapping[str, float] = field(default_factory=lambda: {})
    confidence: float | None = None


@dataclass(frozen=True)
class ScoreAnswer:
    """score: the probability-weighted level index; probabilities by level index."""

    score: float
    probabilities: Mapping[int, float] = field(default_factory=lambda: {})
    confidence: float | None = None


type Answer = YesNoAnswer | ChoiceAnswer | ScoreAnswer
type Answers = dict[str, Answer | DecisionError]


class DecisionClient(Protocol):
    def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
        """Every question's answer by key; one answered badly or refused is a DecisionError.

        A failure of the request as a whole raises DecisionError. timeout: seconds for each HTTP
        attempt, the client's default when None."""
        ...


def read_decision_key(name: str) -> str | None:
    """One decision model's API key from the App-written file; None when not set.

    Pydantic errors would echo the offending value, so this reads the file by hand.
    """
    try:
        text = (data_root() / KEYS_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise DecisionKeysFileError(
            f"Unable to read {KEYS_FILE} ({type(exc).__name__}). {_repair(KEYS_FILE)}"
        ) from None
    try:
        document: object = json.loads(text)
    except (ValueError, RecursionError):
        document = None
    fields = cast(dict[str, object], document) if isinstance(document, dict) else {}
    keys = fields.get("version") == 1 and type(fields["version"]) is int and fields.get("keys")
    if not isinstance(keys, dict) or not all(
        isinstance(value, str) for value in cast(dict[str, object], keys).values()
    ):
        raise DecisionKeysFileError(
            f"Invalid {KEYS_FILE}: needs version 1 and keys as an object of strings. "
            + _repair(KEYS_FILE)
        )
    key = cast(dict[str, str], keys).get(name, "").strip()
    # The key becomes an HTTP header: visible ASCII only, so a stray line break never reaches the
    # HTTP library, whose errors would quote it.
    if not all("!" <= char <= "~" for char in key):
        raise DecisionKeysFileError(
            f"Invalid {KEYS_FILE}: the key contains characters that are not allowed. "
            + _repair(KEYS_FILE)
        )
    return key or None
