"""Compact the published MCP input schemas independently of request validation."""

from typing import Any, cast


def compact_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Remove generated annotations, nullable branches and unused local definitions."""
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
    if used:
        schema["$defs"] = used
    return schema
