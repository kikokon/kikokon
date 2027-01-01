"""Kleine JSON-Schema-Prüfung für openapi.yaml (nur die dort verwendeten Schlüsselwörter)."""
import json
import re
from pathlib import Path

import yaml

SPEC = yaml.safe_load((Path(__file__).resolve().parents[1] / "openapi.yaml").read_text(encoding="utf-8"))
ANNOTATIONS = {"description", "default"}
KEYWORDS = ANNOTATIONS | {
    "$ref", "type", "const", "enum", "required", "properties", "items", "allOf", "anyOf", "oneOf", "not",
    "pattern", "minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems", "maxProperties",
}
TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "null": lambda v: v is None,
}


def unknown_keywords(schema, where):
    """Alle Schlüsselwörter eines Schemas, die diese Prüfung nicht kennt (auch Tippfehler im YAML)."""
    found = [f"{where}: {key}" for key in schema if key not in KEYWORDS]
    children = list(schema.get("properties", {}).items())
    children += [(key, schema[key]) for key in ("items", "not") if key in schema]
    children += [(f"{key}[{i}]", sub) for key in ("allOf", "anyOf", "oneOf") for i, sub in enumerate(schema.get(key, []))]
    for name, child in children:
        found += unknown_keywords(child, f"{where}.{name}")
    return found


def resolve(node):
    while isinstance(node, dict) and "$ref" in node:
        target = SPEC
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        node = target
    return node


def same(a, b):
    return type(a) is type(b) and a == b


def errors(schema, value, where="$"):
    schema = resolve(schema)
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise ValueError(f"Schlüsselwort nicht unterstützt: {sorted(unknown)} bei {where}")
    found = []
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(TYPES[t](value) for t in types):
            return [f"{where}: {json.dumps(value)[:80]} ist nicht {'/'.join(types)}"]
    if "const" in schema and not same(value, schema["const"]):
        found.append(f"{where}: erwartet {schema['const']!r}, war {str(value)[:80]!r}")
    if "enum" in schema and not any(same(value, item) for item in schema["enum"]):
        found.append(f"{where}: {str(value)[:80]!r} nicht in {schema['enum']}")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            found.append(f"{where}: passt nicht zu {schema['pattern']}")
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", len(value)):
            found.append(f"{where}: Länge {len(value)} nicht erlaubt")
    if TYPES["number"](value) and not schema.get("minimum", value) <= value <= schema.get("maximum", value):
        found.append(f"{where}: {value} liegt außerhalb der Grenzen")
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            found.append(f"{where}: Anzahl {len(value)} nicht erlaubt")
        for index, item in enumerate(value if "items" in schema else []):
            found += errors(schema["items"], item, f"{where}[{index}]")
    if isinstance(value, dict):
        found += [f"{where}: Feld {name} fehlt" for name in schema.get("required", []) if name not in value]
        if len(value) > schema.get("maxProperties", len(value)):
            found.append(f"{where}: zu viele Felder ({', '.join(sorted(value))})")
        for name, sub in schema.get("properties", {}).items():
            if name in value:
                found += errors(sub, value[name], f"{where}.{name}")
    for sub in schema.get("allOf", []):
        found += errors(sub, value, where)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            results = [errors(sub, value, where) for sub in schema[key]]
            hits = sum(not result for result in results)
            if not hits or (key == "oneOf" and hits != 1):
                found.append(f"{where}: {hits} Treffer bei {key}: {results}")
    if "not" in schema and not errors(schema["not"], value, where):
        found.append(f"{where}: ausgeschlossener Wert")
    return found


def response_schema(method, path, status):
    """Antwortschema zu einem konkreten Pfad; None, wenn der Vertrag den Status nicht kennt."""
    for template, item in SPEC["paths"].items():
        if re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", template), path) and method.lower() in item:
            response = resolve(item[method.lower()]["responses"].get(str(status)))
            return response and response["content"]["application/json"]["schema"]
    return None


def deviations():
    return {
        entry["id"]: entry
        for item in SPEC["paths"].values() for operation in item.values()
        for entry in operation.get("x-abweichung", [])
    }
