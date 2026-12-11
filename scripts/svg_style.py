#!/usr/bin/env python3
"""Single source of truth for type-scoped relation colours and legend consistency."""
from __future__ import annotations

import re
from typing import Any

HEX_COLOR = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$")


def validate_color(value: Any, field: str) -> str:
    if not isinstance(value, str) or not HEX_COLOR.fullmatch(value):
        raise ValueError(f"{field} requires a #RRGGBB or #RGB colour, not an inherited or invisible colour")
    return value


def style_overrides(model: dict[str, Any], symbols: dict[str, Any]) -> dict[str, str]:
    declared = model.get("style_overrides", {})
    rows = declared.get("relation_types", {}) if isinstance(declared, dict) else {}
    if not isinstance(rows, dict):
        raise ValueError("style_overrides.relation_types must be an object")
    result: dict[str, str] = {}
    for relation_type, style in rows.items():
        if relation_type not in symbols["relations"] or not isinstance(style, dict):
            raise ValueError(f"Unsupported relation-type style override: {relation_type}")
        if "stroke" in style:
            result[relation_type] = validate_color(style["stroke"], f"style_overrides.{relation_type}.stroke")
    legacy: dict[str, str] = {}
    for relation in model.get("relations", []):
        style = relation.get("style", {})
        relation_type = relation.get("type")
        if isinstance(style, dict) and style.get("stroke") not in (None, ""):
            color = validate_color(style["stroke"], f"relations.{relation.get('id')}.style.stroke")
            if relation_type in legacy and legacy[relation_type] != color and result.get(relation_type) != color:
                raise ValueError(f"Conflicting style.stroke values within relation type {relation_type}; use style_overrides.relation_types for one unambiguous legend")
            legacy[relation_type] = color
    # Legacy per-edge colour is normalized to the only unambiguous scoped legend.
    for relation_type, color in legacy.items():
        result.setdefault(relation_type, color)
    return result


def display_port_label(port: dict[str, Any]) -> str:
    label = str(port["label"])
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(str(port['id']))}(?![A-Za-z0-9_])"
    return label if re.search(pattern, label, re.IGNORECASE) else f"{label} [{port['id']}]"


def palette_for_model(model: dict[str, Any], symbols: dict[str, Any]) -> dict[str, str]:
    palette = dict(symbols["palette"])
    palette.update(style_overrides(model, symbols))
    return palette
