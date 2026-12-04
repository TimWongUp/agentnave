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
