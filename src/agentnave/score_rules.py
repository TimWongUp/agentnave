"""Scoring input schemas, per-check rule evaluation, and keep/drop/review verdicts (ADR-0149).

Follows the separation of assertion failure vs execution/model error (promptfoo GradingResult /
ResultFailureReason) and unscored answers (Inspect Score.unscored): a refused, missing, or
unreadable answer never becomes keep or drop; it always forces review.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

from agentnave.decision_model import (
    MAX_LEVELS,
    MAX_OPTIONS,
    Answer,
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    Question,
    Score,
    ScoreAnswer,
    YesNo,
    YesNoAnswer,
)

type Verdict = Literal["keep", "drop", "review"]
type CheckFailureReason = Literal["none", "assertion", "error"]
type CheckKind = Literal["yes_no", "choice", "score"]

_QUESTION_KEY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NUMERIC_LEVEL = re.compile(r"[+-]?\d+(?:\.\d+)?")
MAX_SCORE_ITEMS = 1000
MAX_TOP_N = 100


class ScoreItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str | None, Field(min_length=1, max_length=128)] = None
    kind: Literal["text", "image", "audio", "video", "pdf", "url"]
    text: Annotated[str | None, Field(min_length=1)] = None
    path: Annotated[str | None, Field(min_length=1)] = None
    url: Annotated[str | None, Field(min_length=1)] = None

    @model_validator(mode="after")
    def _validate_kind(self) -> ScoreItemInput:
        if self.kind == "url":
            raise ValueError(
                "暂不支持网址 (URL items are not supported; pass text or a local file path "
                "inside cwd)"
            )
        if self.kind == "text":
            if self.text is None:
                raise ValueError("text item requires text")
            if self.path is not None or self.url is not None:
                raise ValueError("text item must not set path or url")
        else:
            if self.path is None:
                raise ValueError(f"{self.kind} item requires path")
            if self.text is not None or self.url is not None:
                raise ValueError(f"{self.kind} item must not set text or url")
        return self


def _short_label(label: str | None) -> str | None:
    if label is None:
        return None
    cleaned = label.strip()
    if not cleaned:
        raise ValueError("label must not be blank")
    # Imported lazily: mcp_runtime imports score_tasks, which imports this module.
    from agentnave.mcp_runtime import _short_title

    try:
        checked = _short_title(cleaned)
    except ValueError as exc:
        raise ValueError(str(exc).replace("title", "label", 1)) from None
    return checked


class ScoreCheckInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: CheckKind
    instructions: Annotated[str, Field(min_length=1)]
    label: Annotated[str | None, Field(min_length=1), AfterValidator(_short_label)] = None
    options: dict[str, str] | None = None
    levels: list[str] | None = None

    @model_validator(mode="after")
    def _validate_fields(self) -> ScoreCheckInput:
        if self.type == "yes_no":
            if self.options is not None or self.levels is not None:
                raise ValueError("yes_no check must not set options or levels")
        elif self.type == "choice":
            if self.levels is not None:
                raise ValueError("choice check must not set levels")
            if self.options is None or not 2 <= len(self.options) <= MAX_OPTIONS:
                raise ValueError(f"choice check requires 2 to {MAX_OPTIONS} options")
            if any(not k or not v for k, v in self.options.items()):
                raise ValueError("choice options must have non-empty keys and descriptions")
        elif self.type == "score":
            if self.options is not None:
                raise ValueError("score check must not set options")
            if self.levels is None or not 2 <= len(self.levels) <= MAX_LEVELS:
                raise ValueError(f"score check requires 2 to {MAX_LEVELS} levels")
            if any(not level for level in self.levels):
                raise ValueError("score levels must be non-empty strings")
            if all(_NUMERIC_LEVEL.fullmatch(level.strip()) for level in self.levels):
                raise ValueError(
                    "score levels are all bare numbers; the model never sees level indexes, so "
                    "describe the concrete situation each level stands for"
                )
        return self

    def to_question(self) -> Question:
        if self.type == "yes_no":
            return YesNo(self.instructions)
        if self.type == "choice":
            assert self.options is not None
            return Choice(self.instructions, dict(self.options))
        assert self.levels is not None
        return Score(self.instructions, tuple(self.levels))


class ScoreRuleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_probability: Annotated[float | None, Field(ge=0.0, le=1.0)] = None
    allowed: list[str] | None = None
    min_score: Annotated[float | None, Field(ge=0.0)] = None
    min_confidence: Annotated[float | None, Field(ge=0.0, le=1.0)] = None


@dataclass(frozen=True)
class CheckEvaluation:
    """Per-check grading outcome separating rule failure (assertion) from bad answers (error)."""

    passed: bool
    unscored: bool
    failure_reason: CheckFailureReason
    score: float | None = None
    reason: str | None = None
    # Structured counterpart of `reason` for the tray: {"check", "code", ...threshold}.
    why: dict[str, Any] | None = None


@dataclass(frozen=True)
class ItemEvaluation:
    verdict: Verdict
    reasons: tuple[str, ...]
    score: float | None
    has_error: bool
    why: tuple[dict[str, Any], ...] = ()


_MAX_VALIDATION_ERROR_PARTS = 5


def _format_item_validation_error(exc: ValidationError) -> str:
    """Summarize Pydantic item errors without echoing raw input values or unknown keys."""
    parts: list[str] = []
    seen: set[str] = set()
    for err in exc.errors(include_input=False):
        if err.get("type") == "extra_forbidden":
            part = "extra fields are not permitted"
        else:
            loc = ".".join(str(part) for part in err.get("loc", ()))
            msg = str(err.get("msg", "invalid item"))
            part = f"{loc}: {msg}" if loc else msg
        if part in seen:
            continue
        seen.add(part)
        parts.append(part)
        if len(parts) >= _MAX_VALIDATION_ERROR_PARTS:
            break
    return "; ".join(parts) or "invalid item"


def parse_items_jsonl(raw: bytes, *, caller_path: str) -> list[ScoreItemInput]:
    """Parse a strict UTF-8 JSONL manifest of ScoreItemInput objects without echoing content."""
    parsed: list[ScoreItemInput] = []
    seen_ids: set[str] = set()
    # Stream LF-delimited bytes so blank-line floods never allocate a huge split list and
    # JSON strings containing U+2028/U+2029 stay intact (0x0A never occurs inside UTF-8 multibytes).
    for line_no, raw_line in enumerate(io.BytesIO(raw), 1):
        try:
            line = raw_line.decode("utf-8-sig" if line_no == 1 else "utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"Items file {caller_path!r} must be valid UTF-8 JSONL") from None
        stripped = line.strip()
        if not stripped:
            continue
        if len(parsed) >= MAX_SCORE_ITEMS:
            raise ValueError(
                f"Items file {caller_path!r} supports at most {MAX_SCORE_ITEMS} objects per task"
            )
        try:
            record = json.loads(stripped)
        except (ValueError, RecursionError):
            raise ValueError(
                f"Items file {caller_path!r} line {line_no} is not valid JSON"
            ) from None
        if not isinstance(record, dict):
            raise ValueError(f"Items file {caller_path!r} line {line_no} must be a JSON object")
        try:
            item = ScoreItemInput.model_validate(record)
        except ValidationError as exc:
            detail = _format_item_validation_error(exc)
            raise ValueError(f"Items file {caller_path!r} line {line_no}: {detail}") from None
        item_id = item.id if item.id is not None else str(len(parsed) + 1)
        if item_id in seen_ids:
            raise ValueError(
                f"Items file {caller_path!r} line {line_no} duplicates an earlier item id"
            )
        seen_ids.add(item_id)
        parsed.append(item)

    if not parsed:
        raise ValueError(f"Items file {caller_path!r} must contain at least one object")
    return parsed


def normalize_items(items: Sequence[ScoreItemInput]) -> list[tuple[str, ScoreItemInput]]:
    """Assign default sequential ids ("1", "2", ...) and reject duplicate ids."""
    if not items:
        raise ValueError("items must contain at least one object")
    if len(items) > MAX_SCORE_ITEMS:
        raise ValueError(f"items supports at most {MAX_SCORE_ITEMS} objects per task")
    normalized: list[tuple[str, ScoreItemInput]] = []
    seen: set[str] = set()
    for index, item in enumerate(items, 1):
        item_id = item.id if item.id is not None else str(index)
        if item_id in seen:
            raise ValueError(f"duplicate item id {item_id!r}")
        seen.add(item_id)
        normalized.append((item_id, item))
    return normalized


def validate_checks_and_rules(
    checks: Mapping[str, ScoreCheckInput],
    rules: Mapping[str, ScoreRuleInput] | None,
    *,
    top_n: int | None = None,
    rank_by: str | None = None,
) -> tuple[dict[str, Question], dict[str, ScoreRuleInput], str | None]:
    """Validate check keys, match each rule to its check type, and resolve rank_by."""
    if not checks:
        raise ValueError("checks must contain at least one check")
    questions: dict[str, Question] = {}
    for key, check in checks.items():
        if not _QUESTION_KEY.fullmatch(key):
            raise ValueError(f"check key {key!r} must match [A-Za-z0-9_-]{{1,64}}")
        questions[key] = check.to_question()

    validated_rules: dict[str, ScoreRuleInput] = {}
    for key, rule in (rules or {}).items():
        if key not in checks:
            raise ValueError(f"rule key {key!r} does not match any check")
        _validate_rule_for_check(key, checks[key], rule)
        validated_rules[key] = rule

    resolved_rank_by = _resolve_rank_by(checks, top_n=top_n, rank_by=rank_by)
    return questions, validated_rules, resolved_rank_by


def _validate_rule_for_check(key: str, check: ScoreCheckInput, rule: ScoreRuleInput) -> None:
    if check.type == "yes_no":
        if rule.allowed is not None or rule.min_score is not None:
            raise ValueError(f"yes_no rule {key!r} only accepts min_probability and min_confidence")
        if rule.min_probability is None:
            raise ValueError(f"yes_no rule {key!r} requires min_probability")
    elif check.type == "choice":
        assert check.options is not None
        if rule.min_score is not None:
            raise ValueError(
                f"choice rule {key!r} only accepts allowed, min_probability, and min_confidence"
            )
        if not rule.allowed:
            raise ValueError(f"choice rule {key!r} requires non-empty allowed options")
        unknown = [opt for opt in rule.allowed if opt not in check.options]
        if unknown:
            raise ValueError(
                f"choice rule {key!r} references unknown option(s): {', '.join(unknown)}"
            )
    elif check.type == "score":
        assert check.levels is not None
        if rule.allowed is not None or rule.min_probability is not None:
            raise ValueError(f"score rule {key!r} only accepts min_score and min_confidence")
        if rule.min_score is None:
            raise ValueError(f"score rule {key!r} requires min_score")
        max_level = len(check.levels) - 1
        if rule.min_score > max_level:
            raise ValueError(
                f"score rule {key!r} min_score ({rule.min_score}) exceeds max level index ({max_level})"
            )


def _resolve_rank_by(
    checks: Mapping[str, ScoreCheckInput], *, top_n: int | None, rank_by: str | None
) -> str | None:
    if rank_by is not None:
        if rank_by not in checks:
            raise ValueError(f"rank_by {rank_by!r} does not match any check")
        if checks[rank_by].type != "score":
            raise ValueError(f"rank_by {rank_by!r} must name a score check")
        return rank_by
    if top_n is not None:
        score_keys = [key for key, check in checks.items() if check.type == "score"]
        if len(score_keys) == 1:
            return score_keys[0]
        raise ValueError(
            "top_n requires a score check to rank by; pass rank_by naming a score check"
        )
    return None


def _check_confidence(
    key: str, confidence: float | None, min_confidence: float | None
) -> CheckEvaluation | None:
    if min_confidence is None:
        return None
    if confidence is None:
        return CheckEvaluation(
            passed=False,
            unscored=True,
            failure_reason="error",
            reason=f"{key}: confidence missing (need >= {min_confidence:g})",
            why={"check": key, "code": "missing_confidence", "min": min_confidence},
        )
    if confidence < min_confidence:
        return CheckEvaluation(
            passed=False,
            unscored=True,
            failure_reason="error",
            reason=f"{key}: confidence {confidence:.2f} < {min_confidence:g}",
            why={"check": key, "code": "low_confidence", "min": min_confidence},
        )
    return None


def evaluate_check(
    key: str,
    question: Question,
    answer: Answer | DecisionError | None,
    rule: ScoreRuleInput | None,
) -> CheckEvaluation:
    """Evaluate one check answer against its optional rule."""
    if answer is None:
        return CheckEvaluation(
            passed=False,
            unscored=True,
            failure_reason="error",
            reason=f"{key}: missing answer",
            why={"check": key, "code": "missing_answer"},
        )
    if isinstance(answer, DecisionError):
        return CheckEvaluation(
            passed=False,
            unscored=True,
            failure_reason="error",
            reason=f"{key}: {answer.code}: {answer.message}",
            why={"check": key, "code": "provider_error", "error_code": answer.code},
        )
    if isinstance(question, YesNo) and isinstance(answer, YesNoAnswer):
        if low_conf := _check_confidence(
            key, answer.confidence, rule.min_confidence if rule else None
        ):
            return low_conf
        if (
            rule is not None
            and rule.min_probability is not None
            and answer.probability < rule.min_probability
        ):
            return CheckEvaluation(
                passed=False,
                unscored=False,
                failure_reason="assertion",
                score=answer.probability,
                reason=f"{key}: probability {answer.probability:.2f} < {rule.min_probability:g}",
                why={"check": key, "code": "below_min_probability", "min": rule.min_probability},
            )
        return CheckEvaluation(
            passed=True, unscored=False, failure_reason="none", score=answer.probability
        )
    if isinstance(question, Choice) and isinstance(answer, ChoiceAnswer):
        chosen_prob = answer.probabilities.get(answer.choice)
        if low_conf := _check_confidence(
            key, answer.confidence, rule.min_confidence if rule else None
        ):
            return low_conf
        if rule is not None:
            if rule.allowed is not None and answer.choice not in rule.allowed:
                return CheckEvaluation(
                    passed=False,
                    unscored=False,
                    failure_reason="assertion",
                    score=chosen_prob,
                    reason=f"{key}: choice {answer.choice!r} not in {rule.allowed}",
                    why={"check": key, "code": "choice_not_allowed", "allowed": list(rule.allowed)},
                )
            if rule.min_probability is not None:
                if chosen_prob is None:
                    return CheckEvaluation(
                        passed=False,
                        unscored=True,
                        failure_reason="error",
                        reason=f"{key}: probability missing for choice {answer.choice!r}",
                        why={"check": key, "code": "missing_choice_probability"},
                    )
                if chosen_prob < rule.min_probability:
                    return CheckEvaluation(
                        passed=False,
                        unscored=False,
                        failure_reason="assertion",
                        score=chosen_prob,
                        reason=f"{key}: probability {chosen_prob:.2f} < {rule.min_probability:g}",
                        why={
                            "check": key,
                            "code": "below_min_probability",
                            "min": rule.min_probability,
                        },
                    )
        return CheckEvaluation(
            passed=True, unscored=False, failure_reason="none", score=chosen_prob
        )
    if isinstance(question, Score) and isinstance(answer, ScoreAnswer):
        if low_conf := _check_confidence(
            key, answer.confidence, rule.min_confidence if rule else None
        ):
            return low_conf
        if rule is not None and rule.min_score is not None and answer.score < rule.min_score:
            return CheckEvaluation(
                passed=False,
                unscored=False,
                failure_reason="assertion",
                score=answer.score,
                reason=f"{key}: score {answer.score:.2f} < {rule.min_score:g}",
                why={"check": key, "code": "below_min_score", "min": rule.min_score},
            )
        return CheckEvaluation(
            passed=True, unscored=False, failure_reason="none", score=answer.score
        )
    return CheckEvaluation(
        passed=False,
        unscored=True,
        failure_reason="error",
        reason=f"{key}: answer type mismatch",
        why={"check": key, "code": "answer_type_mismatch"},
    )


def evaluate_item(
    questions: Mapping[str, Question],
    answers: Answers,
    rules: Mapping[str, ScoreRuleInput],
    *,
    rank_by: str | None = None,
) -> ItemEvaluation:
    """Combine per-check evaluations into keep / drop / review.

    Any unscored/error check forces review (never keep or drop). All scored & passing -> keep;
    all scored & any assertion failed -> drop.
    """
    evaluations = [
        evaluate_check(key, question, answers.get(key), rules.get(key))
        for key, question in questions.items()
    ]
    any_unscored = any(ev.unscored for ev in evaluations)
    any_failed = any(not ev.passed for ev in evaluations)
    verdict: Verdict = "review" if any_unscored else "drop" if any_failed else "keep"
    reasons = tuple(ev.reason for ev in evaluations if ev.reason is not None)
    why = tuple(ev.why for ev in evaluations if ev.why is not None)
    rank_score: float | None = None
    if rank_by is not None:
        raw = answers.get(rank_by)
        if isinstance(raw, ScoreAnswer):
            rank_score = raw.score
    has_error = any(isinstance(answers.get(key), DecisionError) for key in questions)
    return ItemEvaluation(
        verdict=verdict, reasons=reasons, score=rank_score, has_error=has_error, why=why
    )


def checks_document(
    checks: Mapping[str, ScoreCheckInput], rules: Mapping[str, ScoreRuleInput]
) -> dict[str, Any]:
    """Write-once check metadata for the tray: `scores/<score_id>.checks.json` (ADR-0149 §4)."""
    entries: dict[str, dict[str, Any]] = {}
    for key, check in checks.items():
        entry: dict[str, Any] = {"type": check.type, "instructions": check.instructions}
        if check.label is not None:
            entry["label"] = check.label
        if check.options is not None:
            entry["options"] = dict(check.options)
        if check.levels is not None:
            entry["levels"] = list(check.levels)
        if (rule := rules.get(key)) is not None:
            entry["rule"] = rule.model_dump(exclude_none=True)
        entries[key] = entry
    return {"version": 1, "checks": entries}


def serialize_answers(
    questions: Mapping[str, Question], answers: Answers
) -> dict[str, dict[str, Any]]:
    """Serialize per-check answers for one JSONL record."""
    out: dict[str, dict[str, Any]] = {}
    for key, question in questions.items():
        kind: CheckKind = (
            "yes_no"
            if isinstance(question, YesNo)
            else "choice"
            if isinstance(question, Choice)
            else "score"
        )
        raw = answers.get(key)
        if raw is None:
            out[key] = {
                "type": kind,
                "error": {"code": "bad_response", "message": "Missing answer."},
            }
        elif isinstance(raw, DecisionError):
            out[key] = {
                "type": kind,
                "error": {"code": raw.code, "message": raw.message},
            }
        elif isinstance(raw, YesNoAnswer):
            entry: dict[str, Any] = {"type": "yes_no", "probability": raw.probability}
            if raw.confidence is not None:
                entry["confidence"] = raw.confidence
            out[key] = entry
        elif isinstance(raw, ChoiceAnswer):
            entry = {"type": "choice", "choice": raw.choice}
            if raw.probabilities:
                entry["probabilities"] = dict(raw.probabilities)
            if raw.confidence is not None:
                entry["confidence"] = raw.confidence
            out[key] = entry
        else:
            entry = {"type": "score", "score": raw.score}
            if raw.probabilities:
                entry["probabilities"] = {
                    str(level): prob for level, prob in raw.probabilities.items()
                }
            if raw.confidence is not None:
                entry["confidence"] = raw.confidence
            out[key] = entry
    return out
