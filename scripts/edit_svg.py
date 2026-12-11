#!/usr/bin/env python3
"""Apply bounded evidence-aware edits while preserving non-target SVG objects."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from common import dump_json, evidence_attr, issue, json_sha256, load_json, norm_text, sha256_file, utc_now
from make_schematic import METRICS, add_text, family, node_content_for_box, q
from svg_style import palette_for_model, validate_color


def replace_lines(text: ET.Element, lines: list[str]) -> None:
    existing = text.findall(q("tspan"))
    permitted = {"x", "dy"}
    if any(set(child.attrib) - permitted for child in existing):
        raise ValueError("Mixed local tspan styles require explicit full re-layout; bounded editing will not discard or mismeasure them")
    children = [copy.deepcopy(existing[index]) if index < len(existing) else copy.deepcopy(existing[-1]) if existing else ET.Element(q("tspan")) for index in range(len(lines))]
    for child, value in zip(children, lines):
        child.text = value
    text[:] = children


def update_font_audit(root: ET.Element) -> None:
    meta = root.find(f"{q('metadata')}[@id='font-layout-audit']")
    if meta is None:
        raise ValueError("Measured font audit is required before bounded editing")
    try:
        original = json.loads(meta.text or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("Current SVG font audit is unreadable") from exc
    new = METRICS.audit()
    if original.get("ok") is not True or new.get("ok") is not True:
        raise ValueError("Previous/current font or glyph audit cannot support bounded editing")
    def merge(key: str) -> list[Any]:
        rows: dict[str, Any] = {}
        for section in (original, new):
            for row in section.get(key, []):
                rows[json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))] = row
        return [rows[key] for key in sorted(rows)]
    original.update(faces=merge("faces"), warnings=merge("warnings"), errors=merge("errors"))
    meta.text = json.dumps(original, ensure_ascii=False, separators=(",", ":"))
    meta.set("data-ok", "true")
    root.set("data-font-audit-ok", "true")


def children_semantic(node: ET.Element, role: str) -> ET.Element:
    found = node.find(f"{q('text')}[@data-role='{role}']")
    if found is not None:
        return found
    for tag in ("rect", "ellipse", "line", "path"):
        found = node.find(f"{q(tag)}[@data-role='{role}']")
        if found is not None:
            return found
    raise ValueError(f"Missing independently editable {role} element")


def apply_entity_layout(entity: dict[str, Any], model: dict[str, Any], node: ET.Element, font_size: float) -> None:
    box = children_semantic(node, "node-box")
    width, height = float(box.get("width")), float(box.get("height"))
    content = node_content_for_box(entity, model, font_size, width, height)
    x, y = float(box.get("x")), float(box.get("y"))
    label = children_semantic(node, "node-label")
    label.set("x", f"{x + width/2:g}")
    label.set("y", f"{y + content['title_start']:g}")
    label.set("font-size", f"{font_size:g}")
    replace_lines(label, content["lines"])
    baseline = ET.Element(q("dummy"))
    add_text(baseline, x + width/2, y + content["title_start"], content["lines"], data_role="node-label", text_anchor="middle", fill=label.get("fill", "#172033"), font_size=f"{font_size:g}", font_style="italic" if entity.get("kind") == "gene" else "normal", font_family=family(model))
    for attr in ("data-bbox-x", "data-bbox-y", "data-bbox-width", "data-bbox-height", "data-font-metrics"):
        label.set(attr, baseline[0].get(attr))
    port_y = y + content["port_start"]
    for info in content["ports"]:
        text = node.find(f"{q('text')}[@data-role='port-label'][@data-port-id='{info['id']}']")
        if text is None:
            raise ValueError(f"Local port label {info['id']} is missing; rebuild instead of creating unanchored text")
        text.set("y", f"{port_y:g}")
        replace_lines(text, info["lines"])
        baseline = ET.Element(q("dummy"))
        add_text(baseline, x + 14, port_y, info["lines"], data_role="port-label", data_port_id=info["id"], data_port_label=info["label"], fill=text.get("fill", "#5B6474"), font_size="11", font_family=family(model))
        for attr in ("data-bbox-x", "data-bbox-y", "data-bbox-width", "data-bbox-height", "data-font-metrics"):
            text.set(attr, baseline[0].get(attr))
        port_y += len(info["lines"]) * 14.85 + 4


def execute(args: argparse.Namespace) -> dict[str, Any]:
    input_svg, input_model = Path(args.svg).resolve(), Path(args.model).resolve()
    out_path, model_out = Path(args.out).resolve(), Path(args.model_out).resolve()
    if out_path == input_svg or model_out in {input_svg, input_model} or out_path.is_relative_to(Path("/input")) or model_out.is_relative_to(Path("/input")):
        raise ValueError("Input SVG/model and /input files are protected; choose separate /app/work output paths")
    tree = ET.parse(input_svg)
    root = tree.getroot()
    if root.get("data-schema-version") != "experimental-apparatus-route/v1":
        raise ValueError("Edited SVG must match experimental-apparatus-route/v1")
    original_model = load_json(input_model)
    if root.get("data-model-sha256") != json_sha256(original_model) or root.get("data-case-id") != str(original_model.get("case_id")):
        raise ValueError("Current model/SVG identity or hash is not bound; regenerate a current measured candidate before editing")
    model = copy.deepcopy(original_model)
    before_case = json_sha256(original_model)
    semantic: dict[str, ET.Element] = {}
    for row in root.findall(f".//{q('g')}"):
        key = row.get("data-node-id") or row.get("data-relation-id") or row.get("data-group-id")
        if key:
            if key in semantic:
                raise ValueError(f"Ambiguous cross-type semantic target {key}; fix model IDs before editing")
            semantic[key] = row
    protected: dict[str, ET.Element] = {}
    for name, xpath in (("defs", q('defs')), ("figure-title", f"{q('text')}[@id='figure-title']"), ("legend", f"{q('g')}[@id='layer-legend']"), ("groups", f"{q('g')}[@id='layer-groups']"), ("regions", f"{q('g')}[@id='layer-regions']"), ("charts", f"{q('g')}[@id='layer-charts']"), ("font-audit", f"{q('metadata')}[@id='font-layout-audit']")):
        found = root.find(xpath)
        if found is not None:
            protected[f"__svg__{name}"] = found
    before = {key: ET.tostring(row, encoding="utf-8") for key, row in {**semantic, **protected}.items()}
    entities = {row.get("id"): row for row in model.get("entities", [])}
    relations = {row.get("id"): row for row in model.get("relations", [])}
    edit_doc = load_json(args.edits)
    operations = edit_doc.get("operations", []) if isinstance(edit_doc, dict) else edit_doc
    if not isinstance(operations, list):
        raise ValueError("Edits must be a list or an object with operations[]")
    symbols = load_json(Path(__file__).resolve().parent.parent / "symbols" / "symbols.json")
    changed: set[str] = set()
    expected_globals: set[str] = set()
    records, errors = [], []
    reflow_needed = False
    for index, operation in enumerate(operations, 1):
        op_id = str(operation.get("id", f"op{index}")) if isinstance(operation, dict) else f"op{index}"
        record: dict[str, Any] = {"id": op_id, "timestamp_utc": utc_now(), "status": "pending"}
        try:
            if not isinstance(operation, dict) or not operation.get("reason"):
                raise ValueError("Every edit requires an operation object and a reason")
            kind, target_id = operation.get("op"), operation.get("target")
            if target_id not in semantic:
                raise ValueError(f"Unknown semantic target {target_id!r}")
            target = semantic[target_id]
            if kind == "set_node_label":
                if target_id not in entities:
                    raise ValueError("Label editing target must be a modeled entity")
                value, evidence = operation.get("value"), operation.get("evidence")
                if not isinstance(value, str) or not value.strip() or not isinstance(evidence, list) or not evidence:
                    raise ValueError("A non-empty label and new source evidence are required")
                entity = entities[target_id]
                entity["label"], entity["evidence"] = value, evidence
                target.set("data-label", value)
                target.set("data-evidence", evidence_attr(evidence))
                apply_entity_layout(entity, model, target, float(entity.get("style", {}).get("font_size", 17)))
                changed.add(target_id)
                reflow_needed = True
            elif kind in {"set_fill", "set_stroke", "set_font_size"}:
                if kind in {"set_fill", "set_stroke"}:
                    value = validate_color(operation.get("value"), kind)
                else:
                    value = operation.get("value")
                    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
                        raise ValueError("Font size must be numeric within 8–64 px")
                    value = float(value)
                    if not 8 <= value <= 64:
                        raise ValueError("Font size must be within 8–64 px")
                if target_id in entities:
                    key = {"set_fill": "fill", "set_stroke": "stroke", "set_font_size": "font_size"}[kind]
                    entities[target_id].setdefault("style", {})[key] = value
                    if kind == "set_font_size":
                        apply_entity_layout(entities[target_id], model, target, float(value))
                        reflow_needed = True
                    else:
                        children_semantic(target, "node-box").set(key, value)
                    changed.add(target_id)
                elif target_id in relations and kind == "set_stroke":
                    relation_type = relations[target_id]["type"]
                    override = model.setdefault("style_overrides", {}).setdefault("relation_types", {}).setdefault(relation_type, {})
                    override["stroke"] = value
                    affected = [row for row in model.get("relations", []) if row.get("type") == relation_type]
                    for relation in affected:
                        relation.setdefault("style", {})["stroke"] = value
                        group = semantic[relation["id"]]
                        visual_type = "unknown" if relation.get("direction") == "unknown" else relation_type
                        color = palette_for_model(model, symbols)[visual_type]
                        geometry = children_semantic(group, "edge-geometry")
                        geometry.set("stroke", color)
                        label = group.find(f"{q('text')}[@data-role='edge-label']")
                        if label is not None:
                            label.set("fill", color)
                        changed.add(relation["id"])
                    spec = symbols["relations"][relation_type]
                    marker = root.find(f"{q('defs')}/{q('marker')}[@id='{spec['marker']}-{relation_type}']")
                    if marker is not None:
                        for child in list(marker):
                            if child.tag == q("path"):
                                child.set("fill" if spec["marker"] == "arrow" else "stroke", palette_for_model(model, symbols)[relation_type])
                    legend_line = root.find(f".//{q('g')}[@id='layer-legend']/{q('line')}[@data-relation-type='{relation_type}']")
                    if legend_line is not None:
                        legend_line.set("stroke", palette_for_model(model, symbols)[relation_type])
                    # Other relationship types must remain byte-identical, including their arrows.
                    record.update(scope="relation_type", affected_relations=[row["id"] for row in affected], explanation="One relation type shares one unambiguous colour across edges, arrowheads and legend")
                    expected_globals.update({"__svg__defs", "__svg__legend"})
                else:
                    raise ValueError(f"{kind} is not supported for this target")
            else:
                raise ValueError(f"Unsupported or unsafe structural operation {kind!r}; edit the model and re-render")
            record.update(status="success", operation=kind, target=target_id, reason=operation["reason"])
        except Exception as exc:
            record.update(status="error", error=f"{type(exc).__name__}: {exc}")
            errors.append(issue("edit_failed", str(exc), op_id))
        records.append(record)
    preservation = []
    for key, row in {**semantic, **protected}.items():
        expected = key in changed or key in expected_globals or (key == "__svg__font-audit" and reflow_needed)
        unchanged = before[key] == ET.tostring(row, encoding="utf-8")
        if not expected:
            preservation.append({"id": key, "unchanged": unchanged})
            if not unchanged:
                errors.append(issue("preservation_failed", f"Untouched element {key} changed", key))
        elif key in expected_globals and not unchanged:
            records.append({"status": "expected_scoped_update", "scope": key, "content_changed": True})
    if not errors:
        if reflow_needed:
            update_font_audit(root)
        root.set("data-model-sha256", json_sha256(model))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        ET.indent(tree, space="  ")
        tree.write(out_path, encoding="utf-8", xml_declaration=True)
        dump_json(model_out, model)
    return {
        "schema_version": "experimental-apparatus-edit/v2", "created_at_utc": utc_now(),
        "input_svg": str(input_svg), "output_svg": str(out_path) if not errors else None,
        "input_svg_sha256": sha256_file(input_svg), "output_svg_sha256": sha256_file(out_path) if not errors else None,
        "input_model": str(input_model), "output_model": str(model_out) if not errors else None,
        "input_model_sha256": sha256_file(input_model),
        "model_before_sha256_semantic": before_case,
        "ok": not errors, "operations": records,
        "preserved": {"ok": not errors and all(row["unchanged"] for row in preservation), "elements": preservation, "expected_scoped_updates": sorted(expected_globals)},
        "errors": errors, "next_required_steps": ["model_check with actual source index", "verify_svg with the same source index", "export_svg", "actual current PNG/PDF visual review"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("svg", "model", "edits", "out", "model-out", "report"):
        parser.add_argument(f"--{key}", required=True)
    args = parser.parse_args()
    try:
        report = execute(args)
    except Exception as exc:
        report = {"schema_version": "experimental-apparatus-edit/v2", "created_at_utc": utc_now(), "ok": False, "operations": [], "preserved": {"ok": False, "elements": []}, "errors": [issue("edit_input_or_protection_failure", f"{type(exc).__name__}: {exc}")], "next_required_steps": ["Inspect actual model/source and regenerate a measured candidate before retrying bounded edits"]}
    dump_json(args.report, report)
    print(json.dumps({"ok": report["ok"], "operations": report["operations"], "preserved_ok": report["preserved"]["ok"], "errors": report["errors"]}, ensure_ascii=False, indent=2))
    return 1 if not report["ok"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
