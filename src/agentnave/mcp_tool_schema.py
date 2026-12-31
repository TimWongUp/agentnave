"""Compact the published MCP input schemas independently of request validation."""

import json
from typing import Any, cast


def compact_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Remove generated annotations and nullable branches, and inline local definitions."""
    definitions = schema.pop("$defs", {})
    used: dict[str, dict[str, Any]] = {}

    def visit(node: dict[str, Any]) -> None:
        node.pop("title", None)
        if node.get("default") is None:
            node.pop("default", None)
        branches = node.get("anyOf")
        if isinstance(branches, list):
            non_null = [
                branch
                for branch in cast(list[dict[str, Any]], branches)
                if branch != {"type": "null"}
            ]
            if len(non_null) == 1:
                node.pop("anyOf")
                node.update(non_null[0])
            elif non_null:
                node["anyOf"] = non_null
        reference = node.get("$ref", "")
        if reference.startswith("#/$defs/"):
            name = reference.removeprefix("#/$defs/")
            if name not in used:
                used[name] = definitions[name]
                visit(used[name])
        for key in ("items", "additionalProperties", "not"):
            if isinstance(child := node.get(key), dict):
                visit(cast(dict[str, Any], child))
        for child in node.get("properties", {}).values():
            visit(child)
        for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
            for child in node.get(key, ()):
                visit(child)

    visit(schema)
    inlined = _inline(schema, used, ())
    if "#/$defs/" in json.dumps(inlined):  # a recursive definition keeps its reference
        inlined["$defs"] = used
    return inlined


_REDUNDANT_FACETS = ("minLength", "maxLength", "maxItems", "pattern", "default")
_RUN_ROUND_REDUNDANT_FACETS = (*_REDUNDANT_FACETS, "minItems", "minimum")


def compact_start_agent_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Slim the always-loaded start_agent published schema while keeping server validation intact.

    Pydantic still enforces every strict constraint (forward slice objects, isolation.ref,
    provider_options value types, lengths, patterns, extra='forbid') at call time; the published
    schema keeps the essential shapes and guardrails without verbose JSON Schema noise.
    """
    props = schema.get("properties")
    if isinstance(props, dict):
        for name, field in cast(dict[str, Any], props).items():
            if name != "tasks" and isinstance(field, dict):
                for facet in _REDUNDANT_FACETS:
                    cast(dict[str, Any], field).pop(facet, None)
        tasks = cast(dict[str, Any], props).get("tasks")
        if isinstance(tasks, dict):
            items = cast(dict[str, Any], tasks).get("items")
            if isinstance(items, dict):
                items_dict = cast(dict[str, Any], items)
                items_dict.pop("additionalProperties", None)
                task_props = items_dict.get("properties")
                if isinstance(task_props, dict):
                    tp = cast(dict[str, Any], task_props)
                    if isinstance(forward := tp.get("forward"), dict):
                        tp["forward"] = {
                            "type": "array",
                            "description": cast(dict[str, Any], forward)["description"],
                            "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
                        }
                    if "implementers" in tp:
                        tp["implementers"] = {
                            "type": "array",
                            "description": "Reviewer: author models/IDs",
                            "items": {"type": "string"},
                        }
                    if "isolation" in tp:
                        tp["isolation"] = {
                            "type": "object",
                            "properties": {"ref": {"type": "string"}},
                        }
                    if "provider_options" in tp:
                        tp["provider_options"] = {
                            "type": "object",
                            "description": (
                                "User-named only (model, effort; costly fast only if "
                                "asked); see list_members(provider=...)."
                            ),
                        }
                    for key, field in tp.items():
                        if key not in ("forward", "isolation", "provider_options") and isinstance(
                            field, dict
                        ):
                            for facet in _REDUNDANT_FACETS:
                                cast(dict[str, Any], field).pop(facet, None)
    return schema


def compact_run_round_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Slim the published run_round schema while keeping server Pydantic validation intact.

    Pydantic still enforces every strict constraint (ForwardSlice objects, GroupSeatSpec fields,
    id/account patterns, provider enums on primary & fallbacks, provider_options value types,
    lengths, item counts, extra='forbid') at call time; the published schema keeps clear shapes
    and guardrails without verbose JSON Schema noise.
    """
    props = schema.get("properties")
    if isinstance(props, dict):
        props_dict = cast(dict[str, Any], props)
        if isinstance(forward := props_dict.get("forward"), dict):
            props_dict["forward"] = {
                "type": "array",
                "description": cast(dict[str, Any], forward)["description"],
                "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
            }
        if isinstance(members := props_dict.get("members"), dict):
            members_dict = cast(dict[str, Any], members)
            provider_schema: dict[str, Any] = {"type": "string"}
            access_schema: dict[str, Any] = {"type": "string", "enum": ["read", "write"]}
            items = members_dict.get("items")
            if isinstance(items, dict):
                item_props = cast(dict[str, Any], items).get("properties")
                if isinstance(item_props, dict):
                    item_props_dict = cast(dict[str, Any], item_props)
                    raw_provider = item_props_dict.get("provider")
                    if isinstance(raw_provider, dict) and isinstance(
                        enum := cast(dict[str, Any], raw_provider).get("enum"), list
                    ):
                        provider_schema["enum"] = enum
                    raw_access = item_props_dict.get("access")
                    if isinstance(raw_access, dict) and isinstance(
                        access_desc := cast(dict[str, Any], raw_access).get("description"), str
                    ):
                        access_schema["description"] = access_desc
            props_dict["members"] = {
                "type": "array",
                "description": members_dict["description"],
                "items": {
                    "type": "object",
                    "required": ["id", "provider"],
                    "properties": {
                        "id": {"type": "string"},
                        "provider": provider_schema,
                        "account": {"type": "string"},
                        "fallbacks": {
                            "type": "array",
                            "description": "<=3 {provider,account?} on open; ignored if model set.",
                            "items": {"type": "object"},
                        },
                        "provider_options": {"type": "object"},
                        "cwd": {"type": "string"},
                        "role": {"type": "string"},
                        "access": access_schema,
                    },
                },
            }
        for name, field in props_dict.items():
            if name not in ("forward", "members") and isinstance(field, dict):
                for facet in _RUN_ROUND_REDUNDANT_FACETS:
                    cast(dict[str, Any], field).pop(facet, None)
    return schema


def _inline(node: Any, definitions: dict[str, dict[str, Any]], seen: tuple[str, ...]) -> Any:
    """Replace each local reference with its definition, so hosts that drop $defs (Gemini
    function declarations) still see the fields; a recursive reference stays as it is."""
    if isinstance(node, list):
        return [_inline(item, definitions, seen) for item in cast(list[Any], node)]
    if not isinstance(node, dict):
        return node
    fields = cast(dict[str, Any], node)
    name = str(fields.get("$ref", "")).removeprefix("#/$defs/")
    if name in definitions and name not in seen:
        merged = {**definitions[name], **{k: v for k, v in fields.items() if k != "$ref"}}
        return _inline(merged, definitions, (*seen, name))
    return {key: _inline(value, definitions, seen) for key, value in fields.items()}
