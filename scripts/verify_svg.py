#!/usr/bin/env python3
"""Read back SVG coverage, evidence, marker semantics, geometry, and containment."""
from __future__ import annotations

import argparse
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from common import dump_json, issue, json_sha256, load_json, norm_text, sha256_file, utc_now
from chart_data import resolve_charts
from chart_svg import chart_readback
from svg_style import display_port_label, palette_for_model

SVG_NS = "http://www.w3.org/2000/svg"


def q(tag: str) -> str:
    return f"{{{SVG_NS}}}{tag}"


def semantic_endpoints(relation: dict[str, Any]) -> tuple[str, str]:
    if relation["direction"] == "reverse":
        return relation["target"], relation["source"]
    return relation["source"], relation["target"]


def full_text(element: ET.Element | None) -> str:
    """Concatenate tspan text without adding spaces inside Chinese labels."""
    if element is None:
        return ""
    spans = element.findall(q("tspan"))
    if spans:
        return norm_text("".join(child.text or "" for child in spans))
    return norm_text("".join(element.itertext()))


def geometry(row: ET.Element) -> tuple[tuple[float, float], tuple[float, float]]:
    return (
        (float(row.get("x1", row.get("data-x1"))), float(row.get("y1", row.get("data-y1")))),
        (float(row.get("x2", row.get("data-x2"))), float(row.get("y2", row.get("data-y2")))),
    )


def center(box: ET.Element) -> tuple[float, float]:
    return float(box.get("x")) + float(box.get("width")) / 2, float(box.get("y")) + float(box.get("height")) / 2


def on_border(point: tuple[float, float], box: ET.Element, tolerance: float = 1.0) -> bool:
    x, y = point
    left, top = float(box.get("x")), float(box.get("y"))
    right, bottom = left + float(box.get("width")), top + float(box.get("height"))
    if x < left - tolerance or x > right + tolerance or y < top - tolerance or y > bottom + tolerance:
        return False
    return min(abs(x-left), abs(x-right), abs(y-top), abs(y-bottom)) <= tolerance


def contained(inner: ET.Element, outer: ET.Element) -> bool:
    return (
        float(inner.get("x")) >= float(outer.get("x")) - 0.5 and
        float(inner.get("y")) >= float(outer.get("y")) - 0.5 and
        float(inner.get("x")) + float(inner.get("width")) <= float(outer.get("x")) + float(outer.get("width")) + 0.5 and
        float(inner.get("y")) + float(inner.get("height")) <= float(outer.get("y")) + float(outer.get("height")) + 0.5
    )


def segment_intersects_box(p1: tuple[float, float], p2: tuple[float, float], box: ET.Element) -> bool:
    x1, y1 = p1; dx, dy = p2[0] - x1, p2[1] - y1
    x, y, w, h = (float(box.get(k)) for k in ("x", "y", "width", "height"))
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1-x), (dx, x+w-x1), (-dy, y1-y), (dy, y+h-y1)):
        if abs(p) < 1e-12:
            if q < 0:
                return False
            continue
        ratio = q / p
        if p < 0:
            if ratio > t1: return False
            t0 = max(t0, ratio)
        else:
            if ratio < t0: return False
            t1 = min(t1, ratio)
    return t0 <= t1 + 1e-9


def read_port_position(box: ET.Element, side: str, offset: float) -> tuple[float, float]:
    x, y, w, h = (float(box.get(key)) for key in ("x", "y", "width", "height"))
    if side == "west": return x, y + offset * h
    if side == "east": return x + w, y + offset * h
    if side == "north": return x + offset * w, y
    if side == "south": return x + offset * w, y + h
    raise ValueError(f"Unsupported port side {side}")


def edge_points(row: ET.Element) -> list[tuple[float, float]]:
    if row.tag == q("line"):
        return list(geometry(row))
    tokens = re.findall(r"[A-Za-z]|[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", row.get("d", ""))
    points: list[tuple[float, float]] = []
    index = 0
    while index < len(tokens):
        command = tokens[index]
        if command not in {"M", "L", "C"} or index + 1 >= len(tokens):
            raise ValueError("Only explicit absolute M/L/C SVG paths are accepted for bounded curve inspection")
        n = 6 if command == "C" else 2
        if index + n >= len(tokens):
            raise ValueError(f"Incomplete SVG path command {command}")
        values = [float(value) for value in tokens[index + 1:index + n + 1]]
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Non-finite SVG path coordinate")
        points_segment: list[tuple[float, float]] = []
        if command == "C":
            if not points:
                raise ValueError("Cubic curve requires a prior point")
            p0 = points[-1]
            p1, p2, p3 = tuple(zip(values[::2], values[1::2]))
            for step in range(1, 97):
                t = step / 96
                mt = 1 - t
                points_segment.append((mt**3*p0[0] + 3*mt**2*t*p1[0] + 3*mt*t**2*p2[0] + t**3*p3[0], mt**3*p0[1] + 3*mt**2*t*p1[1] + 3*mt*t**2*p2[1] + t**3*p3[1]))
        else:
            points_segment.append((values[0], values[1]))
        if command == "M" and points:
            points.extend(points_segment)
        else:
            points.extend(points_segment if command == "M" and not points else points_segment)
        index += n + 1
    if len(points) < 2:
        raise ValueError("A connection requires a start and an end point")
    return points


NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"


def text_box(row: ET.Element) -> tuple[float, float, float, float]:
    x, y, width, height = (float(row.get(key)) for key in ("data-bbox-x", "data-bbox-y", "data-bbox-width", "data-bbox-height"))
    if not all(math.isfinite(value) for value in (x, y, width, height)) or width < 0 or height < 0:
        raise ValueError("Invalid finite text bounding box")
    corners = [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]
    transform = row.get("transform", "").strip()
    if transform:
        match = re.fullmatch(rf"rotate\(\s*({NUM})(?:[\s,]+({NUM})[\s,]+({NUM}))?\s*\)", transform)
        if not match:
            raise ValueError(f"Unsupported text transform: {transform}")
        angle = math.radians(float(match.group(1)))
        cx, cy = (float(match.group(2)), float(match.group(3))) if match.group(2) else (0.0, 0.0)
        transformed = []
        for px, py in corners:
            dx, dy = px - cx, py - cy
            transformed.append((cx + math.cos(angle)*dx - math.sin(angle)*dy, cy + math.sin(angle)*dx + math.cos(angle)*dy))
        corners = transformed
    return min(point[0] for point in corners), min(point[1] for point in corners), max(point[0] for point in corners), max(point[1] for point in corners)


def overlap(first: tuple[float, float, float, float], second: tuple[float, float, float, float]) -> bool:
    return first[0] < second[2] - .05 and second[0] < first[2] - .05 and first[1] < second[3] - .05 and second[1] < first[3] - .05


def segment_box(first: tuple[float, float], second: tuple[float, float], box: tuple[float, float, float, float]) -> bool:
    x, y, right, bottom = box
    dx, dy = second[0] - first[0], second[1] - first[1]
    low, high = 0.0, 1.0
    for p, q in ((-dx, first[0]-x), (dx, right-first[0]), (-dy, first[1]-y), (dy, bottom-first[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return False
            continue
        ratio = q / p
        if p < 0:
            if ratio > high:
                return False
            low = max(low, ratio)
        else:
            if ratio < low:
                return False
            high = min(high, ratio)
    return low <= high + 1e-9


def rect_of(element: ET.Element, padding: float = 0) -> tuple[float, float, float, float]:
    x, y, width, height = (float(element.get(key)) for key in ("x", "y", "width", "height"))
    return x-padding, y-padding, x+width+padding, y+height+padding


def check_layout(root: ET.Element, node_boxes: dict[str, ET.Element], edges: dict[str, list[tuple[float, float]]]) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    texts: list[tuple[str, tuple[float, float, float, float], str]] = []
    view_numbers = [float(value) for value in root.get("viewBox", "").replace(",", " ").split()]
    if len(view_numbers) != 4:
        return {"errors": [issue("viewbox_geometry_invalid", "Cannot check text without a numeric four-value viewBox")], "warnings": [], "summary": {"text_boxes": 0, "overlap_candidates": 0}}
    canvas = (view_numbers[0], view_numbers[1], view_numbers[0] + view_numbers[2], view_numbers[1] + view_numbers[3])
    for text in root.findall(f".//{q('text')}"):
        owner_node = next((ancestor for ancestor in root.iter() if text in list(ancestor.iter()) and ancestor.get("data-node-id")), None)
        owner_edge = next((ancestor for ancestor in root.iter() if text in list(ancestor.iter()) and ancestor.get("data-relation-id")), None)
        owner = str(owner_node.get("data-node-id")) if owner_node is not None else str(owner_edge.get("data-relation-id")) if owner_edge is not None else str(text.get("id") or text.get("data-role") or "global_text")
        try:
            box = text_box(text)
            if not overlap(box, canvas):
                errors.append(issue("text_outside_canvas", full_text(text)[:120], role=text.get("data-role"), bounds=box))
            else:
                texts.append((owner, box, full_text(text)[:80]))
        except (TypeError, ValueError) as exc:
            errors.append(issue("text_bounding_box_unverified", f"{full_text(text)[:100]}: {exc}", role=text.get("data-role")))
    for first_index, (owner_a, box_a, label_a) in enumerate(texts):
        for owner_b, box_b, label_b in texts[first_index + 1:]:
            if overlap(box_a, box_b):
                errors.append(issue("text_overlap_candidates", f"{label_a!r} and {label_b!r} overlap; inspect/re-layout, not merely an SVG attribute check", owners=[owner_a, owner_b]))
    node_rects = {entity_id: rect_of(box) for entity_id, box in node_boxes.items()}
    ids = list(node_rects)
    for index, entity_a in enumerate(ids):
        for entity_b in ids[index + 1:]:
            if overlap(node_rects[entity_a], node_rects[entity_b]):
                errors.append(issue("entity_boxes_overlap", f"{entity_a} overlaps {entity_b}"))
        for owner, box, label in texts:
            if owner != entity_a and overlap(node_rects[entity_a], box):
                errors.append(issue("text_crosses_unrelated_entity", f"{label!r} intersects unrelated component {entity_a}"))
    for relation_id, points in edges.items():
        for first, second in zip(points, points[1:]):
            if not all(canvas[0] <= point[0] <= canvas[2] and canvas[1] <= point[1] <= canvas[3] for point in (first, second)):
                errors.append(issue("edge_outside_canvas", relation_id, relation=relation_id))
                break
            hit_node = next((entity_id for entity_id, box in node_rects.items() if entity_id not in {root.find(f".//{q('g')}[@data-relation-id='{relation_id}']").get("data-source"), root.find(f".//{q('g')}[@data-relation-id='{relation_id}']").get("data-target")} and segment_box(first, second, box)), None)
            if hit_node:
                errors.append(issue("connection_crosses_unrelated_component", f"{relation_id} crosses {hit_node}", relation=relation_id, component=hit_node))
                break
            hit_text = next((owner for owner, box, label in texts if owner != relation_id and segment_box(first, second, (box[0]-1.5, box[1]-1.5, box[2]+1.5, box[3]+1.5))), None)
            if hit_text:
                errors.append(issue("connection_crosses_text", f"{relation_id} crosses a text bounding box owned by {hit_text}", relation=relation_id))
                break
    return {"errors": errors, "warnings": warnings, "summary": {"text_boxes": len(texts), "configured_connections": len(edges), "text_overlap_candidates": sum(row.get("code") == "text_overlap_candidates" for row in errors)}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    parser.add_argument("--svg", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--source-index", "--index", dest="source_index")
    args = parser.parse_args()
    model = load_json(args.model)
    symbols = load_json(Path(__file__).resolve().parent.parent / "symbols" / "symbols.json")
    checks: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    try:
        tree = ET.parse(args.svg)
        root = tree.getroot()
    except Exception as exc:
        root = ET.Element(q("svg"))
        errors.append(issue("svg_unreadable", f"{type(exc).__name__}: {exc}"))
    if root.tag != q("svg"):
        errors.append(issue("svg_root", "Root element is not SVG"))
    if root.get("data-schema-version") != model.get("schema_version"):
        errors.append(issue("svg_schema_mismatch", "SVG semantic schema differs from model"))
    if root.get("data-model-sha256") != json_sha256(model):
        errors.append(issue("svg_model_hash_mismatch", "SVG data-model-sha256 does not match the current canonical model", missing_or_actual=root.get("data-model-sha256")))
    if str(root.get("data-case-id")) != str(model.get("case_id")):
        errors.append(issue("svg_case_mismatch", "SVG case_id differs from model"))
    raster = root.findall(f".//{q('image')}")
    if raster:
        errors.append(issue("raster_embedded", "Editable schematic must not contain a whole-figure raster image", count=len(raster)))

    title = root.find(f"{q('text')}[@id='figure-title']")
    if title is None or full_text(title) != norm_text(model.get("title", "")):
        errors.append(issue("figure_title_mismatch", "Visible figure title differs from the model"))
    font_meta = root.find(f"{q('metadata')}[@id='font-layout-audit']")
    try:
        font_audit = json.loads(font_meta.text or "{}") if font_meta is not None else {}
    except json.JSONDecodeError:
        font_audit = {}
    if not font_audit or font_audit.get("ok") is not True or root.get("data-font-audit-ok") != "true":
        errors.append(issue("font_metrics_or_glyphs_unverified", "Measured font audit is missing or reports unresolved metrics/glyph coverage", errors=font_audit.get("errors", [])))
    if font_meta is not None and font_meta.get("data-ok") != root.get("data-font-audit-ok"):
        errors.append(issue("font_audit_inconsistent", "Font audit root flag and metadata disagree"))
    try:
        effective_palette = palette_for_model(model, symbols)
    except ValueError as exc:
        errors.append(issue("relation_style_invalid", str(exc)))
        effective_palette = dict(symbols["palette"])
    markers = {row.get("id"): row for row in root.findall(f"{q('defs')}/{q('marker')}")}
    edge_polylines: dict[str, list[tuple[float, float]]] = {}
    nodes = {row.get("data-node-id"): row for row in root.findall(f".//{q('g')}[@data-node-id]")}
    expected_nodes = {row["id"]: row for row in model.get("entities", [])}
    for entity_id in sorted(set(expected_nodes) - set(nodes)):
        errors.append(issue("entity_missing", entity_id, entity=entity_id))
    for entity_id in sorted(set(nodes) - set(expected_nodes)):
        errors.append(issue("entity_extra", entity_id, entity=entity_id))
    node_boxes: dict[str, ET.Element] = {}
    for entity_id, entity in expected_nodes.items():
        node = nodes.get(entity_id)
        if node is None:
            continue
        if node.get("data-label") != entity.get("label"):
            errors.append(issue("entity_attribute_mismatch", entity_id, entity=entity_id))
        if node.get("data-entity-kind") != entity.get("kind"):
            errors.append(issue("entity_kind_mismatch", entity_id, entity=entity_id))
        expected_step = "" if entity.get("step") is None else str(entity["step"])
        if node.get("data-step", "") != expected_step:
            errors.append(issue("step_attribute_mismatch", entity_id, entity=entity_id, expected=expected_step))
        step_text = node.find(f"{q('text')}[@data-role='node-step']")
        if entity.get("step") is not None and (step_text is None or full_text(step_text) != f"Step {entity['step']}"):
            errors.append(issue("step_label_missing_or_mismatched", entity_id, entity=entity_id))
        expected_aliases = [row.get("name") for row in entity.get("aliases", [])]
        try:
            actual_aliases = json.loads(node.get("data-aliases", "[]"))
        except json.JSONDecodeError:
            actual_aliases = None
        if actual_aliases != expected_aliases:
            errors.append(issue("entity_alias_mismatch", entity_id, entity=entity_id))
        try:
            actual_evidence = json.loads(node.get("data-evidence", "null"))
        except json.JSONDecodeError:
            actual_evidence = None
        if actual_evidence != entity.get("evidence"):
            errors.append(issue("entity_evidence_mismatch", entity_id, entity=entity_id))
        box = node.find(f"{q('rect')}[@data-role='node-box']")
        text = node.find(f"{q('text')}[@data-role='node-label']")
        if box is None or text is None:
            errors.append(issue("entity_not_editable", "Node requires separate rect and text elements", entity=entity_id))
            continue
        node_boxes[entity_id] = box
        style = entity.get("style", {}) if isinstance(entity.get("style", {}), dict) else {}
        expected_fill = style.get("fill") if "fill" in style else entity.get("color", effective_palette["node_fill"])
        expected_stroke = style.get("stroke", effective_palette["node_stroke"])
        if box.get("fill") != expected_fill or box.get("stroke") != expected_stroke:
            errors.append(issue("entity_style_mismatch", entity_id, entity=entity_id, expected_fill=expected_fill, actual_fill=box.get("fill"), expected_stroke=expected_stroke, actual_stroke=box.get("stroke")))
        if full_text(text) != norm_text(entity["label"]):
            errors.append(issue("entity_label_mismatch", entity["label"], entity=entity_id, actual=full_text(text)))
        try:
            font_size = float(text.get("font-size", "17"))
            expected_font_size = float(style.get("font_size", 17))
            if not math.isfinite(font_size) or abs(font_size - expected_font_size) > 1e-6:
                errors.append(issue("entity_font_size_mismatch", entity_id, entity=entity_id, expected=expected_font_size, actual=text.get("font-size")))
        except (TypeError, ValueError):
            errors.append(issue("entity_font_size_unreadable", entity_id, entity=entity_id))
            continue
        usable_width = float(box.get("width")) - 20
        for tspan in text.findall(q("tspan")):
            line = "".join(tspan.itertext())
            units = sum(1.0 if ord(char) < 128 else 1.8 for char in line)
            if units * font_size * 0.52 > usable_width + 1:
                warnings.append(issue("text_fit", "Approximate text width exceeds node; inspect rendered preview", entity=entity_id, text=line))
    checks.append({"check": "entity_coverage_and_editability", "ok": not any(row.get("code", "").startswith("entity_") for row in errors), "expected": len(expected_nodes), "actual": len(nodes)})
    port_points: dict[str, dict[str, tuple[float, float]]] = {}
    for entity_id, entity in expected_nodes.items():
        node, node_box = nodes.get(entity_id), node_boxes.get(entity_id)
        if node is None or node_box is None:
            continue
        actual_ports = {row.get("data-port-id"): row for row in node.findall(f"{q('circle')}[@data-role='port-marker']")}
        expected_ports = {row["id"]: row for row in entity.get("ports", [])}
        for port_id in sorted(set(expected_ports) - set(actual_ports)):
            errors.append(issue("port_missing", port_id, entity=entity_id))
        for port_id in sorted(set(actual_ports) - set(expected_ports)):
            errors.append(issue("port_extra", port_id, entity=entity_id))
        port_points[entity_id] = {}
        for port_id, port in expected_ports.items():
            marker = actual_ports.get(port_id)
            if marker is None:
                continue
            if marker.get("data-port-side") != port["side"] or abs(float(marker.get("data-offset", "-1")) - float(port["offset"])) > 1e-8 or marker.get("data-port-label") != port["label"]:
                errors.append(issue("port_attribute_mismatch", port_id, entity=entity_id))
            if marker.get("data-port-direction", "") != str(port.get("direction", "")):
                errors.append(issue("port_attribute_mismatch", f"direction differs for {port_id}", entity=entity_id))
            try:
                actual_port_evidence = json.loads(marker.get("data-evidence", "null"))
            except json.JSONDecodeError:
                actual_port_evidence = None
            if actual_port_evidence != port.get("evidence"):
                errors.append(issue("port_evidence_mismatch", port_id, entity=entity_id))
            expected_point = read_port_position(node_box, port["side"], float(port["offset"]))
            actual_point = float(marker.get("cx")), float(marker.get("cy"))
            if math.dist(expected_point, actual_point) > 0.6:
                errors.append(issue("port_alignment_failed", port_id, entity=entity_id, expected=expected_point, actual=actual_point))
            port_points[entity_id][port_id] = actual_point
            port_label = node.find(f"{q('text')}[@data-role='port-label'][@data-port-id='{port_id}']")
            displayed_port = display_port_label(port)
            if (port_label is None or port_label.get("data-port-label") != port["label"]
                    or full_text(port_label) != norm_text(displayed_port)):
                errors.append(issue("port_label_mismatch", port_id, entity=entity_id))
    checks.append({"check": "apparatus_ports_alignment", "ok": not any(row.get("code", "").startswith("port_") for row in errors), "expected_ports": sum(len(row.get("ports", [])) for row in expected_nodes.values()), "actual_ports": sum(len(row) for row in port_points.values())})
    checks.append({"check": "step_number_visibility", "ok": not any(row.get("code", "").startswith("step_") for row in errors), "numbered_steps": sum(row.get("step") is not None for row in expected_nodes.values())})

    edges = {row.get("data-relation-id"): row for row in root.findall(f".//{q('g')}[@data-relation-id]")}
    expected_edges = {row["id"]: row for row in model.get("relations", [])}
    for relation_id in sorted(set(expected_edges) - set(edges)):
        errors.append(issue("relation_missing", relation_id, relation=relation_id))
    for relation_id in sorted(set(edges) - set(expected_edges)):
        errors.append(issue("relation_extra", relation_id, relation=relation_id))
    for relation_id, relation in expected_edges.items():
        edge = edges.get(relation_id)
        if edge is None:
            continue
        for attr, key in (("data-source", "source"), ("data-target", "target"), ("data-type", "type"), ("data-direction", "direction")):
            if edge.get(attr) != relation.get(key):
                errors.append(issue("relation_attribute_mismatch", f"{attr} differs", relation=relation_id))
        for attr, key in (("data-mechanism", "mechanism"), ("data-source-port", "source_port"), ("data-target-port", "target_port"), ("data-medium", "medium"), ("data-route", "route")):
            if edge.get(attr, "") != str(relation.get(key, "")):
                errors.append(issue("relation_attribute_mismatch", f"{attr} differs", relation=relation_id))
        try:
            actual_evidence = json.loads(edge.get("data-evidence", "null"))
        except json.JSONDecodeError:
            actual_evidence = None
        if actual_evidence != relation.get("evidence"):
            errors.append(issue("relation_evidence_mismatch", relation_id, relation=relation_id))
        line = edge.find(f"{q('line')}[@data-role='edge-geometry']")
        if line is None:
            line = edge.find(f"{q('path')}[@data-role='edge-geometry']")
        if line is None:
            errors.append(issue("relation_geometry_missing", relation_id, relation=relation_id))
            continue
        visual_type = "unknown" if relation["direction"] == "unknown" else relation["type"]
        spec = symbols["relations"][visual_type]
        expected_dash = spec["dash"]
        if line.get("stroke-dasharray") != expected_dash:
            errors.append(issue("line_style_mismatch", f"Expected dash {expected_dash!r}, got {line.get('stroke-dasharray')!r}", relation=relation_id))
        expected_marker = None if spec["marker"] == "none" or relation["direction"] in {"undirected", "unknown"} else f"url(#{spec['marker']}-{visual_type})"
        if line.get("marker-end") != expected_marker:
            errors.append(issue("marker_end_semantics", f"Expected {expected_marker}, got {line.get('marker-end')}", relation=relation_id))
        expected_start = expected_marker if relation["direction"] == "bidirectional" else None
        if line.get("marker-start") != expected_start:
            errors.append(issue("marker_start_semantics", f"Expected {expected_start}, got {line.get('marker-start')}", relation=relation_id))
        expected_color = effective_palette[visual_type]
        if line.get("stroke") != expected_color:
            errors.append(issue("relation_color_mismatch", f"Expected {expected_color}, got {line.get('stroke')}", relation=relation_id))
        marker_id = expected_marker[5:-1] if expected_marker and expected_marker.startswith("url(#") and expected_marker.endswith(")") else None
        marker_element = markers.get(marker_id) if marker_id else None
        if marker_id and marker_element is None:
            errors.append(issue("marker_definition_missing", marker_id, relation=relation_id))
        elif marker_element is not None:
            color_attribute = "fill" if spec["marker"] == "arrow" else "stroke"
            for child in list(marker_element):
                if child.tag == q("path") and child.get(color_attribute) != expected_color:
                    errors.append(issue("marker_color_mismatch", f"{marker_id} is inconsistent with relation/legend colour", relation=relation_id))
        relation_text = edge.find(f"{q('text')}[@data-role='edge-label']")
        expected_relation_text = "?" if relation["direction"] == "unknown" else norm_text(str(relation.get("label", "")))
        if expected_relation_text and (relation_text is None or full_text(relation_text) != expected_relation_text):
            errors.append(issue("relation_label_mismatch", expected_relation_text, relation=relation_id, actual=full_text(relation_text)))
        try:
            edge_polylines[relation_id] = edge_points(line)
        except ValueError as exc:
            errors.append(issue("edge_path_unreadable", str(exc), relation=relation_id))
        if relation["source"] == relation["target"]:
            warnings.append(issue("self_loop_geometry", "Self-loop requires visual inspection of the rendered preview", relation=relation_id))
            continue
        effective_source, effective_target = semantic_endpoints(relation)
        if effective_source not in node_boxes or effective_target not in node_boxes:
            continue
        p1, p2 = geometry(line)
        rendered_points = edge_polylines.get(relation_id, [])
        if rendered_points and (math.dist(rendered_points[0], p1) > 0.01 or math.dist(rendered_points[-1], p2) > 0.01):
            errors.append(issue("edge_geometry_metadata_mismatch", "Actual SVG path endpoints differ from declared data-x/y endpoints", relation=relation_id))
        src_center, dst_center = center(node_boxes[effective_source]), center(node_boxes[effective_target])
        if math.dist(p1, src_center) > math.dist(p2, src_center) or math.dist(p2, dst_center) > math.dist(p1, dst_center):
            errors.append(issue("marker_geometry_reversed", "Line endpoints do not run from semantic source to semantic target", relation=relation_id))
        if not on_border(p1, node_boxes[effective_source]) or not on_border(p2, node_boxes[effective_target]):
            errors.append(issue("edge_endpoint_detached", "Edge endpoint is not on the semantic node border", relation=relation_id))
        for relation_port_key, entity_id, point, label in (("source_port", effective_source, p1, "source"), ("target_port", effective_target, p2, "target")):
            port_id = relation.get(relation_port_key)
            if port_id:
                actual_point = port_points.get(entity_id, {}).get(port_id)
                if actual_point is None:
                    errors.append(issue("connection_port_missing", f"{label} port {port_id}", relation=relation_id))
                elif math.dist(point, actual_point) > 0.6:
                    errors.append(issue("connection_port_alignment_failed", f"{label} endpoint is not at {entity_id}/{port_id}", relation=relation_id, expected=actual_point, actual=point))
        if line.tag == q("line"):
            for entity_id, unrelated_box in node_boxes.items():
                if entity_id not in {effective_source, effective_target} and segment_intersects_box(p1, p2, unrelated_box):
                    errors.append(issue("connection_crosses_unrelated_component", f"{relation_id} crosses {entity_id}; choose and visually review an external route", relation=relation_id, component=entity_id))
        elif not relation.get("route") and relation.get("source") != relation.get("target"):
            warnings.append(issue("curve_visual_review_required", "Curved/multi-relation routes require rendered-pixel review for clipping and unintended crossings", relation=relation_id))
    checks.append({"check": "relation_semantics_and_geometry", "ok": not any(row.get("code", "").startswith(("relation_", "marker_", "edge_", "line_")) for row in errors), "expected": len(expected_edges), "actual": len(edges)})

    groups = {row.get("data-group-id"): row for row in root.findall(f".//{q('g')}[@data-group-id]")}
    expected_groups = {row["id"]: row for row in model.get("groups", [])}
    for group_id in sorted(set(expected_groups) - set(groups)):
        errors.append(issue("group_missing", group_id, group=group_id))
    for group_id in sorted(set(groups) - set(expected_groups)):
        errors.append(issue("group_extra", group_id, group=group_id))
    for group_id, group in expected_groups.items():
        row = groups.get(group_id)
        if row is None:
            continue
        try:
            members = json.loads(row.get("data-members", "[]"))
        except json.JSONDecodeError:
            members = []
        if members != group.get("members"):
            errors.append(issue("group_members_mismatch", group_id, group=group_id))
        try:
            actual_evidence = json.loads(row.get("data-evidence", "null"))
        except json.JSONDecodeError:
            actual_evidence = None
        if actual_evidence != group.get("evidence"):
            errors.append(issue("group_evidence_mismatch", group_id, group=group_id))
        if full_text(row.find(f"{q('text')}[@data-role='group-label']")) != norm_text(group.get("label", "")):
            errors.append(issue("group_label_mismatch", group_id, group=group_id))
        box = row.find(f"{q('rect')}[@data-role='group-box']")
        if box is None:
            errors.append(issue("group_box_missing", group_id, group=group_id))
            continue
        for member in group.get("members", []):
            if member in node_boxes and not contained(node_boxes[member], box):
                errors.append(issue("containment_failed", f"{member} is not enclosed by {group_id}", group=group_id, entity=member))
        for entity_id, node_box in node_boxes.items():
            if entity_id not in group.get("members", []) and contained(node_box, box):
                errors.append(issue("containment_false_positive", f"Non-member {entity_id} is enclosed by {group_id}", group=group_id, entity=entity_id))
    checks.append({"check": "containment", "ok": not any(row.get("code", "").startswith(("group_", "containment_")) for row in errors), "expected": len(expected_groups), "actual": len(groups)})

    regions = {row.get("data-region-id"): row for row in root.findall(f".//{q('g')}[@data-region-id]") if row.get("data-region-kind")}
    expected_regions = {row["id"]: row for row in model.get("regions", [])}
    for region_id in sorted(set(expected_regions) - set(regions)):
        errors.append(issue("region_missing", region_id, region=region_id))
    for region_id in sorted(set(regions) - set(expected_regions)):
        errors.append(issue("region_extra", region_id, region=region_id))
    for region_id, region in expected_regions.items():
        row = regions.get(region_id)
        if row is None:
            continue
        if row.get("data-region-kind") != region.get("kind"):
            errors.append(issue("region_kind_mismatch", region_id, region=region_id))
        if full_text(row.find(f"{q('text')}[@data-role='region-label']")) != norm_text(region.get("label", "")):
            errors.append(issue("region_label_mismatch", region_id, region=region_id))
        try:
            actual_region_evidence = json.loads(row.get("data-evidence", "null"))
        except json.JSONDecodeError:
            actual_region_evidence = None
        if actual_region_evidence != region.get("evidence"):
            errors.append(issue("region_evidence_mismatch", region_id, region=region_id))
        if region.get("kind") == "membrane" and len(row.findall(f"{q('line')}[@data-role='membrane-line']")) != 2:
            errors.append(issue("membrane_geometry_missing", "A membrane requires two boundary lines", region=region_id))
    localized_entities = set()
    for loc in model.get("localizations", []):
        entity_id, region_id = loc.get("entity"), loc.get("region")
        localized_entities.add(entity_id)
        node, node_box, region = nodes.get(entity_id), node_boxes.get(entity_id), regions.get(region_id)
        if node is None or node_box is None or region is None:
            continue
        if node.get("data-region-id") != region_id or node.get("data-placement") != loc.get("placement"):
            errors.append(issue("localization_attribute_mismatch", entity_id, entity=entity_id))
        region_box = region.find(f"{q('rect')}[@data-role='region-box']")
        if region_box is None:
            errors.append(issue("region_box_missing", region_id, region=region_id)); continue
        if loc.get("placement") == "inside":
            if not contained(node_box, region_box):
                errors.append(issue("compartment_containment_failed", f"{entity_id} is outside {region_id}", entity=entity_id, region=region_id))
        elif loc.get("placement") == "membrane":
            boundaries = region.findall(f"{q('line')}[@data-role='membrane-line']")
            if len(boundaries) == 2:
                y1, y2 = sorted(float(line.get("y1")) for line in boundaries)
                if float(node_box.get("y")) > y1 or float(node_box.get("y")) + float(node_box.get("height")) < y2:
                    errors.append(issue("transmembrane_span_failed", f"{entity_id} does not span both membrane boundaries", entity=entity_id))
    for entity_id, node_box in node_boxes.items():
        if entity_id in localized_entities:
            continue
        for region_id, region in regions.items():
            region_box = region.find(f"{q('rect')}[@data-role='region-box']")
            if region_box is not None and contained(node_box, region_box):
                errors.append(issue("localization_false_positive", f"Unlocalized {entity_id} appears inside {region_id}", entity=entity_id, region=region_id))
    checks.append({"check": "biological_localization_and_membranes", "ok": not any(row.get("code", "").startswith(("region_", "compartment_", "membrane_", "transmembrane_", "localization_")) for row in errors), "regions_expected": len(expected_regions), "regions_actual": len(regions), "localizations_expected": len(model.get("localizations", []))})
    checks.append({"check": "apparatus_entity_kinds_preserved", "ok": not any(row.get("code") in {"entity_kind_mismatch", "entity_alias_mismatch"} for row in errors), "entity_kinds": sorted(set(row.get("kind") for row in model.get("entities", [])))})

    legend = root.find(f".//{q('g')}[@data-legend-types]")
    expected_legend = list(dict.fromkeys(row["type"] for row in model.get("relations", [])))
    if any(row["direction"] == "unknown" for row in model.get("relations", [])):
        expected_legend.append("unknown")
    try:
        actual_legend = json.loads(legend.get("data-legend-types", "[]")) if legend is not None else []
    except json.JSONDecodeError:
        actual_legend = []
    if actual_legend != expected_legend:
        errors.append(issue("legend_coverage", "Legend relation types differ from model", expected=expected_legend, actual=actual_legend))
    for relation_type in expected_legend:
        if legend is None:
            continue
        legend_line = legend.find(f"{q('line')}[@data-relation-type='{relation_type}']")
        if legend_line is None:
            errors.append(issue("legend_style_missing", relation_type, relation_type=relation_type))
        else:
            expected_spec = symbols["relations"][relation_type]
            if legend_line.get("stroke") != effective_palette[relation_type]:
                errors.append(issue("legend_color_mismatch", relation_type, expected=effective_palette[relation_type], actual=legend_line.get('stroke')))
            expected_end = None if expected_spec["marker"] == "none" else f"url(#{expected_spec['marker']}-{relation_type})"
            if legend_line.get("marker-end") != expected_end:
                errors.append(issue("legend_marker_mismatch", relation_type, expected=expected_end, actual=legend_line.get("marker-end")))
            if legend_line.get("stroke-dasharray") != expected_spec["dash"]:
                errors.append(issue("legend_dash_mismatch", relation_type))
    checks.append({"check": "legend_coverage_and_styles", "ok": not any(row.get("code", "").startswith("legend_") for row in errors), "expected": expected_legend, "actual": actual_legend})
    if not view_box_valid(root.get("viewBox")):
        errors.append(issue("viewbox_invalid", "A valid four-number SVG viewBox is required"))

    index_data = load_json(args.source_index) if args.source_index else None
    resolved_data = resolve_charts(model, index_data)
    errors.extend(resolved_data["errors"])
    warnings.extend(resolved_data["warnings"])
    chart_layer = root.find(f"{q('g')}[@id='layer-charts']")
    if chart_layer is not None and resolved_data["charts"]:
        chart_audit = chart_readback(chart_layer, resolved_data["charts"])
        errors.extend(chart_audit["errors"])
        warnings.extend(chart_audit["warnings"])
    elif chart_layer is not None or resolved_data["charts"]:
        errors.append(issue("chart_coverage_mismatch", "SVG chart groups and model chart records differ"))
    checks.append({"check": "source_data_chart_readback", "ok": not any(row.get("code", "").startswith(("chart_", "dataset_")) for row in errors), "expected_charts": len(resolved_data["charts"]), "points": sum(row["point_count"] for row in resolved_data["charts"])})
    layout_audit = check_layout(root, node_boxes, edge_polylines)
    errors.extend(layout_audit["errors"])
    warnings.extend(layout_audit["warnings"])
    checks.append({"check": "measured_geometry_and_text", "ok": not layout_audit["errors"], **layout_audit["summary"]})

    report = {
        "schema_version": "experimental-apparatus-svg-verification/v1",
        "checked_at_utc": utc_now(), "model": str(Path(args.model).resolve()),
        "input_model_file_sha256": sha256_file(args.model), "canonical_model_sha256": json_sha256(model),
        "source_index": str(Path(args.source_index).resolve()) if args.source_index else None,
        "source_index_file_sha256": sha256_file(args.source_index) if args.source_index else None,
        "svg": str(Path(args.svg).resolve()), "input_svg_file_sha256": sha256_file(args.svg), "ok": not errors,
        "summary": {"errors": len(errors), "warnings": len(warnings), "raster_images": len(raster)},
        "checks": checks, "errors": errors, "warnings": warnings,
        "preview_review_required": True,
    }
    dump_json(args.out, report)
    print(json.dumps({"ok": report["ok"], "summary": report["summary"], "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
    return 1 if errors else 0


def view_box_valid(value: str | None) -> bool:
    try:
        numbers = [float(item) for item in (value or "").replace(",", " ").split()]
        return len(numbers) == 4 and numbers[2] > 0 and numbers[3] > 0
    except ValueError:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
