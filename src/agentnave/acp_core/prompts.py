"""Relay ACP native permission and form/question requests.

Interaction and elicitation mapping adapted from T3 Code's AntigravityProtocol.ts.
Copyright (c) 2026 T3 Tools Inc. Licensed under MIT (LICENSE-t3code.txt).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, cast
from uuid import uuid4

from agentnave.acp_core.connection import Connection, Message, obj, objects
from agentnave.native_prompts import mask_secrets

_QUESTION_ID = re.compile(r"q\d{1,8}")
type Emit = Callable[[Message], None]
type Reply = Callable[[Message], Message]
type PermissionPolicy = Literal["ask", "allow_all", "deny_all"]


def _selected(value: object = None) -> Message:
    outcome = (
        {"outcome": "selected", "optionId": value}
        if value is not None
        else {"outcome": "cancelled"}
    )
    return {"outcome": outcome}


def _value(answer: object, choices: list[Message]) -> object:
    for choice in choices:
        if choice["value"] == answer or str(choice["value"]) == answer:
            return choice["value"]
    matching = [choice["value"] for choice in choices if choice["label"] == answer]
    return matching[0] if len(matching) == 1 else None


def _choices(options: list[Message], id_key: str, label_key: str) -> list[Message]:
    return [
        {"value": option[id_key], "label": str(option.get(label_key) or option[id_key])[:512]}
        for option in options
        if isinstance(option.get(id_key), str | int | float | bool)
    ]


def _question(
    text: str, choices: list[Message], *, many: bool = False, other: bool = False
) -> Message:
    return {
        "question": text[:4000],
        "options": choices,
        "multiSelect": many,
        "allowCustomAnswer": other,
    }


def _answers(answer: Message) -> Message:
    return obj(answer.get("answers")) if answer.get("decision") == "allow" else {}


def _pick_option(options: list[Message], kinds: tuple[str, ...]) -> str | None:
    for kind in kinds:
        option = next(
            (
                opt["optionId"]
                for opt in options
                if opt.get("kind") == kind
                and isinstance(opt.get("optionId"), str)
                and opt["optionId"].strip()
            ),
            None,
        )
        if option is not None:
            return option
    return None


@dataclass
class FormField:
    key: str
    text: str
    choices: list[Message]
    many: bool
    other: bool

    def payload(self) -> Message:
        return _question(self.text, self.choices, many=self.many, other=self.other)

    def content(self, answer: object) -> Message:
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Missing form answer")
        if not self.choices:
            return {self.key: answer}
        values: list[object] = []
        others: list[object] = []
        for item in self.items(answer):
            value = _value(item, self.choices)
            if value is None:
                others.append(item)
            elif value not in values:
                values.append(value)
        if (others and not self.other) or (not values and not others):
            raise ValueError("Unknown form choice")
        data: Message = {}
        if values:
            data[self.key] = values if self.many else values[0]
        if others:
            data[f"{self.key}_other"] = "\n".join(map(str, others))
        return data

    def items(self, answer: str) -> list[object]:
        if self.many and _value(answer, self.choices) is None:
            if answer.startswith("["):
                try:
                    values: object = json.loads(answer)
                    if isinstance(values, list):
                        return cast(list[object], values)
                except ValueError:
                    pass
            return [part.strip() for part in answer.split(",") if part.strip()]
        return [answer]


def _fields(params: Message) -> list[FormField]:
    props = obj(obj(params.get("requestedSchema")).get("properties"))
    keys = [key for key in props if not (key.endswith("_other") and key[:-6] in props)]
    if keys and all(_QUESTION_ID.fullmatch(key) for key in keys):
        keys.sort(key=lambda key: int(key[1:]))
    result: list[FormField] = []
    seen: set[str] = set()
    for key in keys[:32]:
        field_obj = obj(props[key])
        many = field_obj.get("type") == "array"
        choice_field = obj(field_obj.get("items")) if many else field_obj
        choices = _choices(
            objects(choice_field.get("oneOf") or choice_field.get("anyOf")), "const", "title"
        )
        if not choices and isinstance(enum := choice_field.get("enum"), list):
            choices = _choices(
                [{"const": value} for value in cast(list[object], enum)], "const", "title"
            )
        text = str(field_obj.get("title") or field_obj.get("description") or key)[:3900]
        if text in seen:
            text = f"{text} ({key[:80]})"
        seen.add(text)
        other = obj(props.get(f"{key}_other")).get("type") == "string"
        result.append(FormField(key, text, choices[:64], many, other))
    return result


def _form_reply(fields: list[FormField], answer: Message) -> Message:
    content: Message = {}
    try:
        answers = _answers(answer)
        for field_obj in fields:
            content.update(field_obj.content(answers.get(field_obj.text)))
    except ValueError:
        return {"action": "cancel"}
    return {"action": "accept", "content": content}


@dataclass
class Prompts:
    connection: Connection
    emit: Emit
    permission_policy: PermissionPolicy = "ask"
    pending: dict[str, tuple[object, Reply]] = field(
        default_factory=dict[str, tuple[object, Reply]]
    )
    _cancel_results: dict[str, Message] = field(default_factory=dict[str, Message])
    cancelled: bool = False

    def _cannot_ask(self) -> bool:
        return self.cancelled or bool(getattr(self.connection, "stdin_eof", False))

    def ask(self, message: Message, sid: str, name: str, raw_input: object) -> None:
        params = obj(message.get("params"))
        if params.get("sessionId") not in (None, sid):
            self.connection.reject(message)
        elif message["method"] == "session/request_permission":
            self._permission(message["id"], params, name, raw_input)
        elif message["method"] == "elicitation/create":
            fields = _fields(params) if params.get("mode") == "form" else []
            if fields and not self._cannot_ask():
                self._ask(
                    message["id"],
                    lambda reply: _form_reply(fields, reply),
                    "question",
                    "ask_question",
                    [field_obj.payload() for field_obj in fields],
                    cancel_result={"action": "cancel"},
                )
            else:
                self.connection.send(id=message["id"], result={"action": "cancel"})
        else:
            self.connection.reject(message)

    def _permission(
        self, request_id: object, params: Message, name: str, raw_input: object
    ) -> None:
        call = obj(params.get("toolCall"))
        options = objects(params.get("options"))
        if self.cancelled:
            self.connection.send(id=request_id, result=_selected())
            return
        if self.permission_policy == "deny_all":
            # ADR-0057: deny_all must always reject session/request_permission, even interaction_ ids.
            option = _pick_option(options, ("reject_once",))
            self.connection.send(id=request_id, result=_selected(option))
            return
        if str(call.get("toolCallId", "")).startswith("interaction_"):
            text = str(call.get("title") or "Choose an option.")[:4000]
            # ADR-0057 / ADR-0141: never forward or select persistent permission rules.
            single_use = [
                opt for opt in options if opt.get("kind") not in ("allow_always", "reject_always")
            ]
            choices = _choices(single_use, "optionId", "name")
            if not choices or self._cannot_ask():
                self.connection.send(id=request_id, result=_selected())
                return
            self._ask(
                request_id,
                lambda reply: _selected(_value(_answers(reply).get(text), choices)),
                "question",
                "ask_question",
                [_question(text, choices)],
                cancel_result=_selected(),
            )
            return

        if self.permission_policy == "allow_all":
            # ADR-0057: never auto-select persistent allow_always rules.
            option = _pick_option(options, ("allow_once",))
            self.connection.send(id=request_id, result=_selected(option))
            return
        if self._cannot_ask():
            self.connection.send(id=request_id, result=_selected())
            return

        def decide(answer: Message) -> Message:
            kind = "allow_once" if answer.get("decision") == "allow" else "reject_once"
            return _selected(_pick_option(options, (kind,)))

        raw = call.get("rawInput")
        if raw is None:
            raw = raw_input
        self._ask(
            request_id,
            decide,
            "permission",
            name,
            tool_input=mask_secrets(json.dumps(raw, ensure_ascii=False))[:8000],
            cancel_result=_selected(),
        )

    def _ask(
        self,
        request_id: object,
        reply: Reply,
        kind: str,
        name: str,
        questions: list[Message] | None = None,
        *,
        tool_input: str = "",
        cancel_result: Message | None = None,
    ) -> None:
        prompt_id = uuid4().hex
        self.pending[prompt_id] = (request_id, reply)
        self._cancel_results[prompt_id] = (
            cancel_result if cancel_result is not None else _selected()
        )
        self.emit(
            {
                "type": "agentnave_prompt",
                "prompt_id": prompt_id,
                "kind": kind,
                "tool_name": name,
                "tool_input": tool_input,
                "questions": questions or [],
            }
        )

    def answer(self, message: Message) -> None:
        if message.get("type") != "agentnave_answer":
            return
        prompt_id = str(message.get("prompt_id"))
        self._cancel_results.pop(prompt_id, None)
        if entry := self.pending.pop(prompt_id, None):
            request_id, reply = entry
            self.connection.send(id=request_id, result=reply(message))

    def cancel_pending(self) -> None:
        for prompt_id, (request_id, _reply) in list(self.pending.items()):
            result = self._cancel_results.pop(prompt_id, _selected())
            self.connection.send(id=request_id, result=result)
            self.emit({"type": "agentnave_prompt_closed", "prompt_id": prompt_id})
        self.pending.clear()
        self._cancel_results.clear()

    def cancel_all(self) -> None:
        self.cancelled = True
        self.cancel_pending()

    def close(self) -> None:
        for prompt_id in self.pending:
            self.emit({"type": "agentnave_prompt_closed", "prompt_id": prompt_id})
        self.pending.clear()
        self._cancel_results.clear()
