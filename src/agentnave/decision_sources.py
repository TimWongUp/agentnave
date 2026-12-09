"""The single source of decision-model providers: names, models, key rules, capabilities and
endpoint checks.

A bottom layer (ADR-0123, ADR-0149): it imports only the standard library, so the App-file
readers, the provider clients and the decision engine share one source of truth without reverse
imports. Provider wire formats stay in their own decision_* modules.
"""

from __future__ import annotations

import ipaddress
import urllib.parse
from dataclasses import dataclass
from typing import Literal

type DecisionProvider = Literal[
    "gemini",
    "openai",
    "typesafe",
    "openrouter",
    "ollama",
    "custom",
    "perplexity",
    "perplexity_local",
]
type Modality = Literal["text", "image", "audio", "video", "pdf"]

DEFAULT_DECISION_PROVIDER: DecisionProvider = "gemini"
GEMINI_MODEL = "gemini-decision-1"
OPENAI_MODEL = "gpt-6-luna"
DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
# Decider for Mac serves the Decisions API on this machine (docs.perplexity.ai, decider-for-mac).
DEFAULT_PERPLEXITY_LOCAL_BASE_URL = "http://127.0.0.1:8080"

DECISION_DEFAULT_MODELS: dict[DecisionProvider, str] = {
    "gemini": GEMINI_MODEL,
    "openai": OPENAI_MODEL,
    "typesafe": "jev-latest",
    "openrouter": "liquid/d1.2-ultra",
    # A versioned name keeps thresholds stable; an alias can move to a newer model.
    "perplexity": "pplx-decider-v1.3",
    "perplexity_local": "pplx-decider-flash-v1.2",
}
# Fixed-model providers accept exactly one model name.
FIXED_DECISION_MODELS: dict[DecisionProvider, str] = {
    "gemini": GEMINI_MODEL,
    "openai": OPENAI_MODEL,
}
# Providers whose endpoint the user may set.
BASE_URL_PROVIDERS: frozenset[DecisionProvider] = frozenset(
    {"ollama", "custom", "perplexity_local"}
)
# The address a provider uses while the file names none; custom has none and requires one.
DEFAULT_BASE_URLS: dict[DecisionProvider, str] = {
    "ollama": DEFAULT_OLLAMA_BASE_URL,
    "perplexity_local": DEFAULT_PERPLEXITY_LOCAL_BASE_URL,
}
# Providers whose endpoint must be on this machine.
LOOPBACK_ONLY_PROVIDERS: frozenset[DecisionProvider] = frozenset({"perplexity_local"})
# Providers that never read decision-keys.json; a local endpoint takes no key.
NO_KEY_PROVIDERS: frozenset[DecisionProvider] = frozenset({"ollama", "perplexity_local"})
# Providers that work with or without a key.
OPTIONAL_KEY_PROVIDERS: frozenset[DecisionProvider] = frozenset({"custom"})


@dataclass(frozen=True)
class SourceCapabilities:
    """What one request to a source may carry, from its official documentation.

    max_questions: questions in one request; a larger request is split. None: no published limit.
    max_request_bytes: text and schema of one request, checked before it is sent.
    """

    modalities: frozenset[Modality]
    max_questions: int | None = None
    max_request_bytes: int | None = None


_TEXT_IMAGE: frozenset[Modality] = frozenset({"text", "image"})

# Gemini: 1 to 1,000 questions; text, image, audio, video and PDF (aistudio decisions-api).
# OpenAI: 1 to 400 questions; text and images (Decisions API reference).
# Ollama: at most 64 questions; local text and schema within 64 KiB (docs.ollama.com systemone).
# Perplexity groups an oversized request itself, so it is never split here (decisions docs).
# OpenRouter's modalities depend on the model; a custom endpoint promises only text.
CAPABILITIES: dict[DecisionProvider, SourceCapabilities] = {
    "gemini": SourceCapabilities(
        frozenset({"text", "image", "audio", "video", "pdf"}), max_questions=1000
    ),
    "openai": SourceCapabilities(_TEXT_IMAGE, max_questions=400),
    "typesafe": SourceCapabilities(_TEXT_IMAGE),
    "openrouter": SourceCapabilities(_TEXT_IMAGE),
    "ollama": SourceCapabilities(_TEXT_IMAGE, max_questions=64, max_request_bytes=64 * 1024),
    "custom": SourceCapabilities(frozenset({"text"})),
    "perplexity": SourceCapabilities(_TEXT_IMAGE),
    "perplexity_local": SourceCapabilities(_TEXT_IMAGE),
}

_DECISION_BASE_URL_MAX_LENGTH = 512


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


def validate_decision_base_url(raw: str, *, loopback_only: bool = False) -> str:
    """Validate and normalize a decision endpoint base URL (matching the tray rules).

    loopback_only: the endpoint must be on this machine (LOOPBACK_ONLY_PROVIDERS).
    """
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
    if loopback_only and not is_loopback_host(host):
        raise ValueError(
            "decision_base_url must be a loopback host (localhost, 127.0.0.1, ::1) for this source"
        )
    if parsed.scheme == "http" and not is_loopback_host(host):
        raise ValueError(
            "decision_base_url allows http only for loopback hosts (localhost, 127.0.0.1, ::1)"
        )
    return cleaned
