"""The scenario JSON schema: the installed bskforge's, ``[[events]]`` and ``[[objectives]]``.

bskforge documents most fields only in each model's ``Attributes:`` docstring section;
``scenario_schema`` copies those lines onto the properties so the editor can show them.
"""

from __future__ import annotations

import copy
import functools
import re
from collections.abc import Mapping, Sequence
from typing import Any

from bskforge.schema import ScenarioConfig

from console.tomledit import PathPart
from sim.objectives import OBJECTIVES
from sim.objectives import SECTION as OBJECTIVES_SECTION
from sim.scenario_events import EVENTS, SECTION

_ATTR_LINE = re.compile(r"^\s{4}(\w+):\s*(.*)$")
_CONT_LINE = re.compile(r"^\s{8,}(\S.*)$")


def _attribute_docs(description: str) -> dict[str, str]:
    """Parse a Google-style ``Attributes:`` section into ``{field: text}``."""
    docs: dict[str, str] = {}
    lines = description.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == "Attributes:")
    except StopIteration:
        return docs
    current: str | None = None
    for line in lines[start + 1 :]:
        if (match := _ATTR_LINE.match(line)) is not None:
            current = match.group(1)
            docs[current] = match.group(2).strip()
        elif current and (match := _CONT_LINE.match(line)) is not None:
            docs[current] += " " + match.group(1).strip()
        elif line.strip():
            current = None
    return docs


def _summary(description: str) -> str:
    head = description.split("\n\n", 1)[0]
    return " ".join(head.split())


@functools.cache
def scenario_schema() -> dict[str, Any]:
    """Return the scenario JSON schema with field help and model summaries filled in."""
    schema = copy.deepcopy(ScenarioConfig.model_json_schema())
    events = EVENTS.json_schema()
    clash = set(events.get("$defs", {})) & set(schema.get("$defs", {}))
    if clash:
        raise RuntimeError(f"[[events]] models clash with bskforge's: {sorted(clash)}")
    schema.setdefault("$defs", {}).update(events.pop("$defs", {}))
    schema["properties"][SECTION] = {
        **events,
        "title": "Events",
        "x-doc": "Instructor commands the run applies at a time or on a condition (orrery).",
    }
    objectives = OBJECTIVES.json_schema()
    clash = set(objectives.get("$defs", {})) & set(schema["$defs"])
    if clash:
        raise RuntimeError(f"[[objectives]] models clash with others: {sorted(clash)}")
    schema["$defs"].update(objectives.pop("$defs", {}))
    schema["properties"][OBJECTIVES_SECTION] = {
        **objectives,
        "title": "Objectives",
        "x-doc": "What the trainee must achieve; graded after the run (orrery).",
    }
    models = [schema, *schema.get("$defs", {}).values()]
    for model in models:
        description = model.get("description", "")
        docs = _attribute_docs(description)
        if description:
            model["x-summary"] = _summary(description)
        for name, prop in model.get("properties", {}).items():
            if name in docs:
                prop.setdefault("x-doc", docs[name])
    return schema


class SchemaIndex:
    """Resolve the schema node that governs a document path."""

    def __init__(self, schema: Mapping[str, Any] | None = None) -> None:
        """Index ``schema``, the bskforge scenario schema by default."""
        self.schema = schema if schema is not None else scenario_schema()
        self.defs: Mapping[str, Any] = self.schema.get("$defs", {})

    def deref(self, node: Mapping[str, Any]) -> Mapping[str, Any]:
        """Follow ``$ref`` links until a concrete node."""
        seen = 0
        while "$ref" in node:
            name = str(node["$ref"]).rsplit("/", 1)[-1]
            node = self.defs[name]
            seen += 1
            if seen > 32:
                raise ValueError(f"schema reference loop at {name}")
        return node

    def variant(self, node: Mapping[str, Any], value: object) -> Mapping[str, Any] | None:
        """Pick the branch of a union that ``value`` belongs to; None when no branch fits."""
        node = self.deref(node)
        choices = node.get("oneOf") or node.get("anyOf")
        if not choices:
            return node
        discriminator = node.get("discriminator")
        if discriminator and isinstance(value, Mapping):
            tag = value.get(discriminator["propertyName"])
            target = discriminator.get("mapping", {}).get(tag)
            if target:
                return self.deref({"$ref": target})
        for choice in choices:
            resolved = self.deref(choice)
            if resolved.get("type") == "null":
                continue
            picked = self.variant(resolved, value)
            if picked is not None and _json_type_fits(picked, value):
                return picked
        return None

    def node_at(self, path: Sequence[PathPart], doc: object) -> Mapping[str, Any] | None:
        """Return the schema node for ``path``, using ``doc`` to choose union branches."""
        node: Mapping[str, Any] | None = self.schema
        value = doc
        for part in path:
            if node is None:
                return None
            node = self.variant(node, value)
            if node is None:
                return None
            if isinstance(part, int):
                items = node.get("items")
                prefix = node.get("prefixItems")
                node = prefix[part] if prefix and part < len(prefix) else items
                value = value[part] if isinstance(value, list) and part < len(value) else None
            else:
                props = node.get("properties", {})
                if part in props:
                    node = props[part]
                elif isinstance(node.get("additionalProperties"), Mapping):
                    node = node["additionalProperties"]
                else:
                    return None
                value = value.get(part) if isinstance(value, Mapping) else None
        return self.variant(node, value) if node is not None else None

    def coerce(self, node: Mapping[str, Any] | None, value: object) -> object:
        """Turn integers into floats where the schema says ``number``, recursively."""
        if node is None:
            return value
        resolved = self.variant(node, value)
        if resolved is None:
            return value
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and _types(resolved) == {"number"}:
            return float(value)
        if isinstance(value, Mapping):
            props = resolved.get("properties", {})
            return {k: self.coerce(props.get(k), v) for k, v in value.items()}
        if isinstance(value, list):
            prefix = resolved.get("prefixItems")
            items = resolved.get("items")
            return [
                self.coerce(prefix[i] if prefix and i < len(prefix) else items, v)
                for i, v in enumerate(value)
            ]
        return value


def _types(node: Mapping[str, Any]) -> set[str]:
    kind = node.get("type")
    if isinstance(kind, list):
        return set(kind)
    return {kind} if isinstance(kind, str) else set()


def _json_type_fits(node: Mapping[str, Any], value: object) -> bool:
    types = _types(node)
    if not types or value is None:
        return True
    if isinstance(value, bool):
        return "boolean" in types
    if isinstance(value, int):
        return bool(types & {"integer", "number"})
    if isinstance(value, float):
        return "number" in types
    if isinstance(value, str):
        return "string" in types
    if isinstance(value, list):
        return "array" in types
    if isinstance(value, Mapping):
        return "object" in types
    return True
