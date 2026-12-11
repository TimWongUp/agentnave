"""The single source of decision-model providers: names, models, key rules, capabilities and
endpoint checks.

A bottom layer (ADR-0123, ADR-0149): it imports only the standard library, so the App-file
readers, the provider clients and the decision engine share one source of truth without reverse
imports. Provider wire formats stay in their own decision_* modules.
"""

from __future__ import annotations

import ipaddress
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, get_args

from typing_extensions import TypeIs

type DecisionProvider = Literal[
    "gemini", "openai", "typesafe", "openrouter", "custom", "perplexity"
]
# A source the service no longer offers (ADR-0149): a file naming it still reads, its seats kept,
# but every decision call refuses it until the user chooses another source.
type RetiredDecisionProvider = Literal["ollama"]
type Modality = Literal["text", "image", "audio", "video", "pdf"]
# Local files sent through the source's file upload API rather than inline (ADR-0149 §5).
type MediaModality = Literal["audio", "video", "pdf"]

DEFAULT_DECISION_PROVIDER: DecisionProvider = "gemini"
GEMINI_MODEL = "gemini-decision-1"
OPENAI_MODEL = "gpt-6-luna"

DECISION_DEFAULT_MODELS: dict[DecisionProvider, str] = {
    "gemini": GEMINI_MODEL,
    "openai": OPENAI_MODEL,
    # Versioned names keep thresholds stable; an alias such as jev-latest can move to a newer model.
    "typesafe": "jev-1.14.0",
    "openrouter": "liquid/d1.2-ultra",
    "perplexity": "pplx-decider-v1.3",
}
# Fixed-model providers accept exactly one model name.
FIXED_DECISION_MODELS: dict[DecisionProvider, str] = {
    "gemini": GEMINI_MODEL,
    "openai": OPENAI_MODEL,
}
# Providers whose endpoint the user sets; it is required.
BASE_URL_PROVIDERS: frozenset[DecisionProvider] = frozenset({"custom"})
# Providers that work with or without a key.
OPTIONAL_KEY_PROVIDERS: frozenset[DecisionProvider] = frozenset({"custom"})


@dataclass(frozen=True)
class MediaLimit:
    """One uploaded media modality: its size ceiling and the MIME types the source lists."""

    max_bytes: int
    mime_types: frozenset[str]


@dataclass(frozen=True)
class SourceCapabilities:
    """What one request to a source may carry, from its official documentation.

    max_questions: questions in one request; a larger request is split. None: no published limit.
    max_concurrency: per-task ceiling on concurrent item requests to this source.
    max_image_bytes: raw local image size ceiling before base64 encoding; None when images are unsupported.
    image_mime_types: accepted image MIME types when "image" is in modalities.
    media: audio, video and PDF limits for sources that take them through file upload.
    """

    modalities: frozenset[Modality]
    max_questions: int | None = None
    max_concurrency: int = 8
    max_image_bytes: int | None = None
    image_mime_types: frozenset[str] = frozenset()
    media: Mapping[MediaModality, MediaLimit] = field(
        default_factory=lambda: dict[MediaModality, MediaLimit]()
    )


_TEXT_IMAGE: frozenset[Modality] = frozenset({"text", "image"})
_MB = 1024 * 1024
_COMMON_IMAGE_MIMES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)
_PNG_JPEG_MIMES: frozenset[str] = frozenset({"image/png", "image/jpeg"})
_PERPLEXITY_IMAGE_MIMES: frozenset[str] = frozenset({"image/png", "image/jpeg", "image/webp"})
_GB = 1024 * _MB
# Gemini media through the Files API: 2 GB per file; PDFs 50 MB (its 1,000-page limit is left to
# Gemini). MIME types are the subset of the Decisions API lists the service recognizes by header.
_GEMINI_MEDIA: dict[MediaModality, MediaLimit] = {
    "audio": MediaLimit(
        2 * _GB,
        frozenset({"audio/wav", "audio/mp3", "audio/flac", "audio/ogg", "audio/m4a", "audio/aac"}),
    ),
    "video": MediaLimit(2 * _GB, frozenset({"video/mp4", "video/mov", "video/webm"})),
    "pdf": MediaLimit(50 * _MB, frozenset({"application/pdf"})),
}

# Gemini: 1 to 1,000 questions; text, image, audio, video and PDF (aistudio decisions-api).
# OpenAI: 1 to 400 questions; text and images (Decisions API reference).
# TypeSafe: PNG/JPEG images up to 16 MiB via assets + TypeSafe-Danger-Zone-Images header.
# Perplexity groups an oversized request itself, so it is never split here (decisions docs).
# OpenRouter's modalities depend on the model; a custom endpoint promises only text.
# Local image scoring accepts only PNG, JPEG, GIF, and WebP (full magic-byte signatures).
CAPABILITIES: dict[DecisionProvider, SourceCapabilities] = {
    "gemini": SourceCapabilities(
        frozenset({"text", "image", "audio", "video", "pdf"}),
        max_questions=1000,
        max_concurrency=8,
        max_image_bytes=20 * _MB,
        image_mime_types=_COMMON_IMAGE_MIMES,
        media=_GEMINI_MEDIA,
    ),
    "openai": SourceCapabilities(
        _TEXT_IMAGE,
        max_questions=400,
        max_concurrency=8,
        max_image_bytes=20 * _MB,
        image_mime_types=_COMMON_IMAGE_MIMES,
    ),
    "typesafe": SourceCapabilities(
        _TEXT_IMAGE,
        max_concurrency=8,
        max_image_bytes=16 * _MB,
        image_mime_types=_PNG_JPEG_MIMES,
    ),
    "openrouter": SourceCapabilities(
        _TEXT_IMAGE,
        max_concurrency=8,
        max_image_bytes=16 * _MB,
        image_mime_types=_COMMON_IMAGE_MIMES,
    ),
    "custom": SourceCapabilities(frozenset({"text"}), max_concurrency=4),
    "perplexity": SourceCapabilities(
        _TEXT_IMAGE,
        max_concurrency=4,
        max_image_bytes=16 * _MB,
        image_mime_types=_PERPLEXITY_IMAGE_MIMES,
    ),
}


def sources_supporting(modality: Modality) -> list[DecisionProvider]:
    """Decision sources whose capability table declares support for modality."""
    return [
        provider
        for provider, capabilities in CAPABILITIES.items()
        if modality in capabilities.modalities
    ]


_DECISION_BASE_URL_MAX_LENGTH = 512


def is_retired_decision_provider(
    provider: DecisionProvider | RetiredDecisionProvider,
) -> TypeIs[RetiredDecisionProvider]:
    return provider in get_args(RetiredDecisionProvider.__value__)


def retired_decision_provider_message(provider: str) -> str:
    return (
        f"Decision source {provider!r} has been removed; choose another one in Settings → "
        "Orchestration → Decision model."
    )


def is_loopback_host(host: str) -> bool:
    """True for localhost, 127.0.0.1, ::1, and any loopback IP address.

    An IPv4-mapped IPv6 address (::ffff:127.0.0.1) is not loopback here, matching the tray's rule.
    """
    stripped = host.strip("[]")
    if stripped.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(stripped)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return False
    return address.is_loopback


def validate_decision_base_url(raw: str) -> str:
    """Validate and normalize a decision endpoint base URL (matching the tray rules)."""
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        raise ValueError("decision_base_url must not be empty")
    if len(cleaned) > _DECISION_BASE_URL_MAX_LENGTH:
        raise ValueError(
            f"decision_base_url must be at most {_DECISION_BASE_URL_MAX_LENGTH} characters"
        )
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("decision_base_url must not contain spaces or control characters")
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError as exc:
        raise ValueError("decision_base_url must be a valid URL") from exc
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("decision_base_url must be an http or https URL with a host")
    authority = cleaned.split("://", 1)[1].split("/", 1)[0]
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or "@" in authority
        or "\\" in authority
    ):
        raise ValueError("decision_base_url must not contain userinfo")
    if parsed.query or parsed.fragment or "?" in cleaned or "#" in cleaned:
        raise ValueError("decision_base_url must not contain query or fragment")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("decision_base_url has an invalid port") from exc
    if authority.endswith(":") or port == 0:
        raise ValueError("decision_base_url has an invalid port")
    host = parsed.hostname
    if not host:
        raise ValueError("decision_base_url must contain a host")
    if parsed.scheme == "http" and not is_loopback_host(host):
        raise ValueError(
            "decision_base_url allows http only for loopback hosts (localhost, 127.0.0.1, ::1)"
        )
    return cleaned
