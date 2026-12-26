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
            cast(dict[str, Any], tasks).pop("maxItems", None)  # the description says 1-8 tasks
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
                            "description": "Review: models/task ids that wrote the change",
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
