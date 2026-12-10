"""A small JSON Schema validator for the schemas under schemas/ (standard library only).

Enforces the keywords in KEYWORDS; $ref names "#/$defs/<name>" or another file of schemas/
("<name>.schema.json"). Other keywords are ignored, as in JSON Schema, so tests/test_protocol.py
refuses a schema that uses a keyword outside KEYWORDS and ANNOTATIONS.
"""
from __future__ import annotations

import json
import pathlib
import re

SCHEMA_DIR = pathlib.Path(__file__).resolve().parent.parent / "schemas"
KEYWORDS = frozenset({"type", "enum", "const", "properties", "required", "additionalProperties", "items",
                      "minItems", "maxItems", "minimum", "maximum", "minLength", "maxLength", "pattern",
                      "allOf", "anyOf", "oneOf", "not", "if", "then", "$ref"})
ANNOTATIONS = frozenset({"$schema", "$id", "$defs", "title", "description"})
_FILE_REF = re.compile(r"([a-z_]+)\.schema\.json")

_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: type(v) is int,
    "number": lambda v: type(v) in (int, float),
    "boolean": lambda v: type(v) is bool,
    "null": lambda v: v is None,
}


def load(name):
    """A schema file from schemas/, e.g. load("task")."""
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


def errors(instance, schema, root=None, path="$"):
    """Every violation as "<path>: <problem>"; an empty list means the instance is valid."""
    root = schema if root is None else root
    found = []
    if "$ref" in schema:
        ref = schema["$ref"]
        target, _, pointer = ref.partition("#")
        if target:
            match = _FILE_REF.fullmatch(target)
            if not match:
                raise ValueError(f"unsupported $ref {ref}")
            root = load(match[1])
        if not pointer:
            return errors(instance, root, root, path)
        if not pointer.startswith("/$defs/"):
            raise ValueError(f"unsupported $ref {ref}")
        return errors(instance, root["$defs"][pointer[len("/$defs/"):]], root, path)
    kind = schema.get("type")
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(_TYPES[k](instance) for k in kinds):
            return [f"{path}: expected {' or '.join(kinds)}"]
    if "const" in schema and instance != schema["const"]:
        found.append(f"{path}: expected {schema['const']!r}")
    if "enum" in schema and instance not in schema["enum"]:
        found.append(f"{path}: expected one of {schema['enum']}")
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            found.append(f"{path}: shorter than {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            found.append(f"{path}: longer than {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            found.append(f"{path}: does not match {schema['pattern']}")
    if type(instance) in (int, float):
        if "minimum" in schema and instance < schema["minimum"]:
            found.append(f"{path}: below {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            found.append(f"{path}: above {schema['maximum']}")
    if isinstance(instance, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in instance:
                found.append(f"{path}: missing {key}")
        extra = schema.get("additionalProperties", True)
        for key, value in instance.items():
            if key in props:
                found += errors(value, props[key], root, f"{path}.{key}")
            elif extra is False:
                found.append(f"{path}: unexpected field {key}")
            elif isinstance(extra, dict):
                found += errors(value, extra, root, f"{path}.{key}")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            found.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            found.append(f"{path}: more than {schema['maxItems']} items")
        for index, value in enumerate(instance if "items" in schema else []):
            found += errors(value, schema["items"], root, f"{path}[{index}]")
    for sub in schema.get("allOf", []):
        found += errors(instance, sub, root, path)
    if "anyOf" in schema and not any(not errors(instance, s, root, path) for s in schema["anyOf"]):
        found.append(f"{path}: matches none of anyOf")
    if "oneOf" in schema:
        matched = sum(1 for s in schema["oneOf"] if not errors(instance, s, root, path))
        if matched != 1:
            found.append(f"{path}: matches {matched} of oneOf, expected exactly 1")
    if "not" in schema and not errors(instance, schema["not"], root, path):
        found.append(f"{path}: matches a schema it must not")
    if "if" in schema and not errors(instance, schema["if"], root, path):
        found += errors(instance, schema.get("then", {}), root, path)
    return found


def validate(instance, name):
    """Raise ValueError listing every violation of schemas/<name>.schema.json."""
    problems = errors(instance, load(name))
    if problems:
        raise ValueError(f"{name}: " + "; ".join(problems))
    return instance
