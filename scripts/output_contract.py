#!/usr/bin/env python3
"""Preserve the case's actual output-contract fields, JSON types and constraints."""
from __future__ import annotations

import copy
import json
import math
import re
from typing import Any

JSON_TYPES = {"null", "boolean", "object", "array", "number", "integer", "string"}
STATUS_WORDS = {"running", "pending", "complete", "completed", "success", "succeeded", "done", "partial", "failed", "failed_input"}
STATUS_LITERAL = re.compile(r"^\s*[A-Za-z_]+\s*(?:[/|]\s*[A-Za-z_]+\s*)*$")


def specs(contract: Any) -> dict[str, Any]:
    if isinstance(contract, dict):
        return {str(key): copy.deepcopy(value) for key, value in contract.items() if str(key)}
    rows: dict[str, Any] = {}
    if isinstance(contract, str) and contract:
        rows[contract] = None
    elif isinstance(contract, list):
        for item in contract:
            if isinstance(item, str) and item:
                rows[item] = None
            elif isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]:
                rows[item["name"]] = copy.deepcopy(value) if isinstance((value := item.get("value", item)), dict) else item
    return rows


def _literal_enum(raw: Any) -> list[Any] | None:
    if isinstance(raw, str) and STATUS_LITERAL.fullmatch(raw):
        values = [word.strip() for word in re.split(r"[/|]", raw)]
        if values and all(value in STATUS_WORDS for value in values):
            return values
    return None


def declared_types(raw: Any) -> set[str] | None:
    if isinstance(raw, str) and raw in JSON_TYPES:
        return {raw}
    if not isinstance(raw, dict):
        return None
    value = raw.get("type")
    if isinstance(value, str) and value in JSON_TYPES:
        return {value}
    if isinstance(value, list) and value and all(isinstance(row, str) and row in JSON_TYPES for row in value):
        return set(value)
    return None


def enum_values(raw: Any) -> list[Any] | None:
    if isinstance(raw, dict) and isinstance(raw.get("enum"), list):
        return raw["enum"]
    return _literal_enum(raw)


def _matches_type(value: Any, kind: str) -> bool:
    if kind == "null":
        return value is None
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    return True


def coerce(value: Any, raw: Any, field: str) -> Any:
    """Adapt known generated values without inventing measurements or paths."""
    kinds = declared_types(raw)
    if not kinds or value is None or any(_matches_type(value, kind) for kind in kinds):
        return value
    if "string" in kinds:
        if isinstance(value, str):
            return value
        if isinstance(value, dict) and (field in {"editable_source", "editable_svg", "rendered_preview", "export_artifact", "exported_artifacts"}):
            path = value.get("svg") or value.get("path")
            if isinstance(path, str):
                return path
        if isinstance(value, list) and value and isinstance(value[0], dict):
            paths = [row.get("path") for row in value if isinstance(row.get("path"), str)]
            if len(paths) == 1:
                return paths[0]
            if paths and field in {"export_artifact", "exported_artifacts"}:
                return paths[0]
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    if "object" in kinds:
        wrapped: dict[str, Any]
        if isinstance(value, list):
            wrapped = {"artifacts" if "artifact" in field else "items": value}
        else:
            wrapped = {"value": value}
        schema = raw if isinstance(raw, dict) else {}
        for required in schema.get("required", []) if isinstance(schema.get("required", []), list) else []:
            if required not in wrapped:
                if required in {"artifacts", "items"} and isinstance(value, list):
                    wrapped[required] = value
                elif required == "value":
                    wrapped[required] = value
        return wrapped
    if "array" in kinds:
        return value if isinstance(value, list) else [value]
    if "boolean" in kinds and field == "status":
        return value == "complete"
    # Do not manufacture numerical data, and do not coerce a number to a false zero.
    return value


def empty_value(raw: Any) -> Any:
    kinds = declared_types(raw)
    if not kinds:
        return None
    if "null" in kinds:
        return None
    if "object" in kinds:
        return {}
    if "array" in kinds:
        return []
    if "string" in kinds:
        return ""
    if "boolean" in kinds:
        return False
    # null remains explicit for numbers/unknown types; fabricated zero is forbidden.
    return None


def _words(status: str) -> list[str]:
    if status == "complete":
        return ["complete", "completed", "success", "succeeded", "done"]
    if status == "failed_input":
        return ["failed_input", "failed", "partial", "pending"]
    if status == "partial":
        return ["partial", "failed_input", "failed", "pending"]
    return ["running", "pending"]


def status_value(status: str, raw: Any) -> Any:
    kinds = declared_types(raw)
    enum = enum_values(raw)
    if enum is not None:
        match = next((word for word in _words(status) if word in enum), None)
        if match is None and "boolean" in (kinds or set()):
            return status == "complete"
        return match
    value: Any = status if not kinds or "string" in kinds or "boolean" not in kinds else status == "complete"
    if kinds and "object" in kinds:
        keys = raw.get("properties", {}) if isinstance(raw, dict) else {}
        key = next((key for key in ("status", "state", "code", "value") if key in keys), "status")
        value = {key: status}
    elif kinds and "array" in kinds:
        value = [status]
    return value


def status_code(value: Any) -> str:
    if isinstance(value, dict):
        return next((str(value[key]) for key in ("status", "state", "code", "value") if isinstance(value.get(key), str)), "")
    if isinstance(value, list) and len(value) == 1:
        return status_code(value[0])
    if value is True:
        return "complete"
    if value is False:
        return "partial"
    return value if isinstance(value, str) else ""


def validate_value(value: Any, raw: Any, pointer: str, errors: list[dict[str, str]]) -> None:
    kinds = declared_types(raw)
    if kinds and not any(_matches_type(value, kind) for kind in kinds):
        errors.append({"code": "contract_type_mismatch", "path": pointer, "expected": sorted(kinds), "actual": type(value).__name__})
        return
    enum = enum_values(raw)
    if enum is not None and value not in enum:
        errors.append({"code": "contract_enum_mismatch", "path": pointer, "expected": enum, "actual": value})
    if not isinstance(raw, dict):
        return
    if isinstance(value, dict) and isinstance(raw.get("properties"), dict):
        required = raw.get("required", []) if isinstance(raw.get("required"), list) else []
        for key in required:
            if isinstance(key, str) and key not in value:
                errors.append({"code": "contract_required_missing", "path": f"{pointer}.{key}"})
        for key, child in value.items():
            if key in raw["properties"]:
                validate_value(child, raw["properties"][key], f"{pointer}.{key}", errors)
    if isinstance(value, list) and isinstance(raw.get("items"), (dict, str)):
        for index, child in enumerate(value):
            validate_value(child, raw["items"], f"{pointer}[{index}]", errors)


def unsupported_features(raw: Any, pointer: str = "output_contract", depth: int = 0) -> list[str]:
    if depth > 20:
        return [f"{pointer}: nesting over the validation depth limit"]
    unsupported = {"allOf", "oneOf", "anyOf", "$ref", "format", "pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength", "minItems", "maxItems", "uniqueItems", "patternProperties", "dependentRequired", "additionalProperties"}
    found: list[str] = []
    if isinstance(raw, dict):
        found.extend(f"{pointer}.{key}" for key in sorted(unsupported & set(raw)))
        for key in ("properties",):
            if isinstance(raw.get(key), dict):
                for name, value in raw[key].items():
                    found.extend(unsupported_features(value, f"{pointer}.{key}.{name}", depth + 1))
        if isinstance(raw.get("items"), (dict, list)):
            found.extend(unsupported_features(raw["items"], f"{pointer}.items", depth + 1))
    elif isinstance(raw, list):
        for index, value in enumerate(raw):
            found.extend(unsupported_features(value, f"{pointer}[{index}]", depth + 1))
    return found


def field_names(contract: Any) -> list[str]:
    return list(specs(contract))
