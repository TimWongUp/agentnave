"""Which model family reviews whose work (ADR-0172).

A family is the model's vendor line (Claude, GPT, Gemini...), read from the model name alone: the
CLI or account that runs a model says nothing about it. An unrecognized name has no family, so it
never counts as different from an implementer.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

from agentnave.naming import MODEL_FAMILIES

MAX_IMPLEMENTERS = 16

type Relation = Literal["different", "same", "unknown"]
# latest_task: only the newest writing task of a shared checkout, so others may be missing.
type ImplementerSource = Literal["caller", "task", "latest_task"]

# Names that carry no family word of MODEL_FAMILIES, matched from the start of the name.
_NAME_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(o\d|chatgpt|codex)(?![a-z0-9])"), "GPT"),
    (re.compile(r"(opus|sonnet|haiku|fable)(?![a-z])"), "Claude"),
    (re.compile(r"hy\d"), "Hunyuan"),
    (re.compile(r"seed(?![a-z])"), "Doubao"),
    (re.compile(r"(mistral|codestral|devstral|magistral)(?![a-z])"), "Mistral"),
    (re.compile(r"llama(?![a-z])"), "Llama"),
)
_VENDORS = {
    "anthropic": "Claude",
    "openai": "GPT",
    "codex": "GPT",  # how a gateway lists Codex's own OpenAI models (adapters/codex_models.py)
    "google": "Gemini",
    "x-ai": "Grok",
    "xai": "Grok",
    "moonshotai": "Kimi",
    "z-ai": "GLM",
    "zai": "GLM",
    "mistralai": "Mistral",
}


def _named_family(name: str) -> str | None:
    found = [(name.find(key), family) for key, family in MODEL_FAMILIES.items() if key in name]
    if found:
        return min(found)[
            1
        ]  # the first family word names the model; later ones what it is built on
    return next((family for pattern, family in _NAME_PATTERNS if pattern.match(name)), None)


def model_family(model: str | None) -> str | None:
    """The vendor family of a model name, or None when the name does not tell."""
    parts = [part for part in (model or "").strip().lower().split("/") if part]
    if not parts:
        return None
    if family := _named_family(parts[-1]):
        return family
    return next(
        (family for part in reversed(parts[:-1]) if (family := _VENDORS.get(part))),
        None,
    )


@dataclass(frozen=True)
class Implementer:
    model: str
    source: ImplementerSource

    @property
    def family(self) -> str | None:
        return model_family(self.model)


class ImplementerPayload(TypedDict):
    model: str
    family: NotRequired[str]
    source: ImplementerSource


class ReviewFamily(TypedDict):
    """How the reviewer's model family relates to the implementers', for the review record."""

    relation: Relation
    reviewer_model: str
    reviewer_family: NotRequired[str]
    implementers: NotRequired[list[ImplementerPayload]]
    note: str


def families(implementers: Iterable[Implementer]) -> frozenset[str]:
    return frozenset(item.family for item in implementers if item.family is not None)


def cross_family(model: str | None, avoid: frozenset[str]) -> bool:
    """Whether the model's family is known and is none of the implementers'."""
    family = model_family(model)
    return family is not None and family not in avoid


def family_first[T](
    items: Sequence[T], model_of: Callable[[T], str | None], avoid: frozenset[str]
) -> list[T]:
    """Candidates of another known family first; the user's order holds within both groups."""
    if not avoid:
        return list(items)
    return sorted(items, key=lambda item: not cross_family(model_of(item), avoid))


def passed_over_reason(model: str, avoid: frozenset[str]) -> str:
    family = model_family(model)
    if family is None:
        return "model family not recognized; tried after other families"
    assert family in avoid
    return f"same model family as an implementer ({family})"


def relation_to(model: str | None, implementers: Sequence[Implementer]) -> Relation:
    family = model_family(model)
    if family is not None and family in families(implementers):
        return "same"
    if family is None or not implementers or any(item.family is None for item in implementers):
        return "unknown"
    return "different"


def review_family(
    model: str, implementers: Sequence[Implementer], *, named: bool = False, prefer: bool = True
) -> ReviewFamily:
    """named: the caller chose the reviewer's CLI or model, so nothing was reordered.
    prefer: whether another family went first; the user can turn that off."""
    ordered = prefer and not named
    relation = relation_to(model, implementers)
    family = model_family(model)
    if relation == "different":
        note = "Reviewer's model family differs from every implementer's."
    elif relation == "same":
        note = f"Same-family review ({family})" + (
            ": no candidate of another known family is available." if ordered else "."
        )
    elif not implementers:
        note = "Implementer models unknown" + (
            ", so candidates kept the configured order." if ordered else "."
        )
    else:
        unrecognized = [item.model or "unnamed" for item in implementers if item.family is None]
        if family is None:
            unrecognized.insert(0, model or "unnamed reviewer model")
        note = f"Cannot confirm a cross-family review; unrecognized: {', '.join(unrecognized)}."
    if any(item.source == "latest_task" for item in implementers):
        note += (
            " In this shared checkout only the newest writing task was counted; if others wrote "
            "the change, pass their task ids as implementers."
        )
    if named:
        note += " The caller named this reviewer; candidates were not reordered."
    elif not prefer:
        note += (
            " Candidates kept the configured order: the user turned off preferring a different "
            "model family."
        )
    if relation != "different":
        note += " State this in the review record."
    payload: ReviewFamily = {"relation": relation, "reviewer_model": model, "note": note}
    if family is not None:
        payload["reviewer_family"] = family
    if implementers:
        payload["implementers"] = [_implementer_payload(item) for item in implementers]
    return payload


def _implementer_payload(item: Implementer) -> ImplementerPayload:
    payload: ImplementerPayload = {"model": item.model or "unnamed", "source": item.source}
    if item.family is not None:
        payload["family"] = item.family
    return payload
