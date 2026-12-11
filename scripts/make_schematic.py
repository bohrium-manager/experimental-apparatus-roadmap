#!/usr/bin/env python3
"""Render an evidence-complete semantic model as layered, editable SVG."""
from __future__ import annotations

import argparse
import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from chart_data import resolve_charts
from chart_svg import render_charts
from common import SCHEMA_VERSION, dump_json, evidence_attr, json_sha256, load_json, utc_now
from svg_style import display_port_label, palette_for_model
from text_layout import NarrowTextBox, TextMetrics, styled_family

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)
DEFAULT_FONT = "Arial, Noto Sans CJK SC, Noto Sans, sans-serif"
METRICS = TextMetrics()


def q(tag: str) -> str:
    return f"{{{SVG_NS}}}{tag}"


def family(model: dict[str, Any]) -> str:
    return str(model.get("canvas", {}).get("font_family", DEFAULT_FONT))


def wrap_label(text: str, max_units: float = 24, font_size: float = 17, font_family: str = DEFAULT_FONT) -> list[str]:
    # Keep the original API while using actual fonts and never truncating lines.
    return METRICS.wrap(text, max_units * font_size * 0.52, font_size, font_family)


def title_geometry(lines: list[str], size: float, label_font: str, has_step: bool, width: float, has_ports: bool) -> dict[str, float]:
    conventional = 45.0 if has_step else 26.0
    top_clearance = 32.0 if has_step else 14.0
    tight = METRICS.bbox(lines, size, label_font, width/2, 0, "middle")
    start = max(conventional, top_clearance - tight["y"])
    last_baseline = start + max(0, len(lines)-1)*size*1.35
    final_box = METRICS.bbox([lines[-1]], size, label_font, width/2, last_baseline, "middle")
    descent_below_baseline = max(0.0, final_box["y"] + final_box["height"] - last_baseline)
    port_start = last_baseline + max(22.0 if has_ports else 17.0, descent_below_baseline + 14.0)
    return {"title_start": round(start, 3), "last_baseline": round(last_baseline, 3), "port_start": round(port_start, 3)}


def node_spec(entity: dict[str, Any], model: dict[str, Any], font_size: float | None = None) -> dict[str, Any]:
    font = family(model)
    label_font = styled_family(font, style="italic" if entity.get("kind") == "gene" else "normal")
    size = float(font_size if font_size is not None else entity.get("style", {}).get("font_size", 17))
    try:
        lines = METRICS.wrap(entity["label"], 230, size, label_font)
    except NarrowTextBox:
        lines = METRICS.wrap(entity["label"], 340, size, label_font)
    width = max(180.0, min(385.0, max(METRICS.width(line, size, label_font) for line in lines) + 44.0))
    ports: list[dict[str, Any]] = []
    for port in entity.get("ports", []):
        shown = display_port_label(port)
        rows = METRICS.wrap(shown, width - 28, 11, font)
        ports.append({"id": port["id"], "label": port["label"], "lines": rows})
    body_geometry = title_geometry(lines, size, label_font, entity.get("step") is not None, width, bool(ports))
    body_height = sum(len(row["lines"]) * 14.85 + 4 for row in ports)
    height = max(90.0, body_geometry["port_start"] + body_height + 16.0)
    return {"lines": lines, "ports": ports, "width": width, "height": height, "font_size": size, **body_geometry}


def fit_node(box: dict[str, Any], spec: dict[str, Any], rank: int, y: float, row_height: float) -> None:
    box.update(x=round(box["x"], 3), y=round(y + (row_height - spec["height"]) / 2, 3), width=round(spec["width"], 3), height=round(spec["height"], 3), lines=spec["lines"], port_lines=spec["ports"], rank=rank, title_start=spec["title_start"], port_start=spec["port_start"], label_font_size=spec["font_size"])
    box["cx"], box["cy"] = round(box["x"] + box["width"] / 2, 3), round(box["y"] + box["height"] / 2, 3)


def semantic_endpoints(relation: dict[str, Any]) -> tuple[str, str]:
    if relation["direction"] == "reverse":
        return relation["target"], relation["source"]
    return relation["source"], relation["target"]


def longest_ranks(model: dict[str, Any]) -> tuple[dict[str, int], list[str]]:
    ids = [row["id"] for row in model["entities"]]
    outgoing = {node: [] for node in ids}
    indegree = {node: 0 for node in ids}
    for relation in model.get("relations", []):
        if relation["direction"] not in {"forward", "reverse"}:
            continue
        src, dst = semantic_endpoints(relation)
        if src == dst or dst in outgoing[src]:
            continue
        outgoing[src].append(dst)
        indegree[dst] += 1
    ranks = {node: 0 for node in ids}
    queue = sorted(node for node in ids if indegree[node] == 0)
    visited: list[str] = []
    while queue:
        node = queue.pop(0)
        visited.append(node)
        for dst in outgoing[node]:
            ranks[dst] = max(ranks[dst], ranks[node] + 1)
            indegree[dst] -= 1
            if indegree[dst] == 0:
                queue.append(dst)
    return ranks, sorted(set(ids) - set(visited))


def border_point(center: tuple[float, float], toward: tuple[float, float], box: dict[str, float]) -> tuple[float, float]:
    cx, cy = center
    dx, dy = toward[0] - cx, toward[1] - cy
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return center
    tx = box["width"] / 2 / abs(dx) if abs(dx) > 1e-9 else math.inf
    ty = box["height"] / 2 / abs(dy) if abs(dy) > 1e-9 else math.inf
    scale = min(tx, ty)
    return cx + dx * scale, cy + dy * scale


def port_position(box: dict[str, Any], port: dict[str, Any]) -> tuple[float, float]:
    side, offset = port["side"], float(port["offset"])
    if side == "west":
        return float(box["x"]), float(box["y"]) + offset * float(box["height"])
    if side == "east":
        return float(box["x"]) + float(box["width"]), float(box["y"]) + offset * float(box["height"])
    if side == "north":
        return float(box["x"]) + offset * float(box["width"]), float(box["y"])
    return float(box["x"]) + offset * float(box["width"]), float(box["y"]) + float(box["height"])


def connection_normal(box: dict[str, Any], port: dict[str, Any] | None, point: tuple[float, float]) -> tuple[float, float]:
    side = port.get("side") if port else min((("west", abs(point[0]-box["x"])), ("east", abs(point[0]-box["x"]-box["width"])), ("north", abs(point[1]-box["y"])), ("south", abs(point[1]-box["y"]-box["height"]))), key=lambda row: row[1])[0]
    return {"west": (-1.0, 0.0), "east": (1.0, 0.0), "north": (0.0, -1.0), "south": (0.0, 1.0)}[side]


def stub_route(p1: tuple[float, float], p2: tuple[float, float], source_normal: tuple[float, float], target_normal: tuple[float, float], source_box: dict[str, Any] | None = None, target_box: dict[str, Any] | None = None) -> str:
    """Preserve exact endpoints and keep outward port stubs clear of node interiors."""
    stub = 28.0
    a = (p1[0] + source_normal[0]*stub, p1[1] + source_normal[1]*stub)
    b = (p2[0] + target_normal[0]*stub, p2[1] + target_normal[1]*stub)
    if source_box and target_box and source_normal == (1.0, 0.0) and target_normal == (-1.0, 0.0):
        source_bottom = source_box["y"] + source_box["height"]
        gap = target_box["y"] - source_bottom
        if gap > 0:
            # A control point merely outside an edge is not sufficient: curves
            # can subsequently enter a box through its top. The outer lanes
            # below keep every intermediate point on the exterior of both ends.
            if gap < 2*stub:
                y1 = y2 = source_bottom + gap/2
            else:
                y1, y2 = max(a[1], source_bottom + stub), min(b[1], target_box["y"] - stub)
            return f"M {p1[0]:g} {p1[1]:g} L {a[0]:g} {a[1]:g} L {a[0]:g} {y1:g} L {b[0]:g} {y2:g} L {b[0]:g} {b[1]:g} L {p2[0]:g} {p2[1]:g}"
    dx, dy = b[0]-a[0], b[1]-a[1]
    c1 = (a[0] + (0.45*dx if source_normal[0] == 0 else 0), a[1] + (0.45*dy if source_normal[0] != 0 else 0))
    c2 = (b[0] - (24 if target_normal[0] != 0 else 0.45*dx), b[1] - (24 if target_normal[0] == 0 else 0.15*dy))
    return f"M {p1[0]:g} {p1[1]:g} L {a[0]:g} {a[1]:g} C {c1[0]:g} {c1[1]:g}, {c2[0]:g} {c2[1]:g}, {b[0]:g} {b[1]:g} L {p2[0]:g} {p2[1]:g}"


def title_lines_and_top(model: dict[str, Any], width: float) -> tuple[list[str], float]:
    lines = METRICS.wrap(model["title"], max(90.0, width - 90), 25, styled_family(family(model), "700"))
    return lines, max(105.0, 48 + max(0, len(lines) - 1) * 33.75 + 57)


def legend_types(model: dict[str, Any]) -> list[str]:
    result = list(dict.fromkeys(row["type"] for row in model.get("relations", [])))
    if any(row["direction"] == "unknown" for row in model.get("relations", [])):
        result.append("unknown")
    return result


def group_boxes(model: dict[str, Any], boxes: dict[str, dict[str, Any]], title_pad: float = 45) -> dict[str, dict[str, Any]]:
    result = {}
    for group in model.get("groups", []):
        members = [boxes[member] for member in group["members"]]
        x1, y1 = min(box["x"] for box in members) - 25, min(box["y"] for box in members) - title_pad
        x2, y2 = max(box["x"] + box["width"] for box in members) + 25, max(box["y"] + box["height"] for box in members) + 25
        result[group["id"]] = {"x": x1, "y": y1, "width": x2 - x1, "height": y2 - y1}
    return result


def make_layout(model: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    width = float(model.get("canvas", {}).get("width", 1200))
    margin, top = 70.0, title_lines_and_top(model, width)[1]
    ownership = {member: group["id"] for group in model.get("groups", []) for member in group["members"]}
    ranks, cyclic = longest_ranks(model)
    if cyclic:
        warnings.append("Directed cycle retained at the same/base rank: " + ", ".join(cyclic))
    rows: dict[int, list[dict[str, Any]]] = {}
    for entity in model["entities"]:
        rows.setdefault(ranks[entity["id"]], []).append(entity)
    boxes, required_width, y = {}, width, top
    for rank in sorted(rows):
        ordered = sorted(rows[rank], key=lambda row: (ownership.get(row["id"], ""), row["id"]))
        specs = [(row, node_spec(row, model)) for row in ordered]
        gap = max(80.0, float(model.get("layout", {}).get("node_gap", 42)))
        required = sum(spec["width"] for _, spec in specs) + gap * max(0, len(specs) - 1) + 2 * margin
        required_width = max(required_width, required)
        total = sum(spec["width"] for _, spec in specs) + gap * max(0, len(specs) - 1)
        x, row_height = (max(width, required) - total) / 2, max(spec["height"] for _, spec in specs)
        for entity, spec in specs:
            box = {"id": entity["id"], "x": x}
            fit_node(box, spec, rank, y, row_height)
            boxes[entity["id"]] = box
            x += spec["width"] + gap
        y += row_height + max(115.0, float(model.get("layout", {}).get("rank_gap", 105)))
    if required_width > width:
        updated = dict(model)
        updated["canvas"] = {**model.get("canvas", {}), "width": required_width}
        layout, more = make_layout(updated)
        layout["warnings"] = [f"Canvas width expanded from {width:g} to {required_width:g} to avoid node overlap"] + more
        return layout, layout["warnings"]
    legends = legend_types(model)
    legend_y, rows_n = y - 40, math.ceil(max(1, len(legends)) / 4)
    height = max(float(model.get("canvas", {}).get("height", 760)), legend_y + 65 * rows_n + 45)
    return {"schema_version": "evidence-schematic-layout/v1", "created_at_utc": utc_now(), "width": width, "height": height, "nodes": boxes, "groups": group_boxes(model, boxes), "legend_types": legends, "legend_y": legend_y, "warnings": warnings}, warnings


def make_biological_layout(model: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Rank within source-declared regions; membranes have one transmembrane rank."""
    if not model.get("regions"):
        return make_layout(model)
    warnings: list[str] = []
    ranks, cyclic = longest_ranks(model)
    if cyclic:
        warnings.append("Directed feedback retained and routed on separated curves: " + ", ".join(cyclic))
    ownership = {member: group["id"] for group in model.get("groups", []) for member in group["members"]}
    localization = {row["entity"]: row for row in model.get("localizations", [])}
    assigned = set(localization) & {row["id"] for row in model["entities"]}
    sections = sorted(model["regions"], key=lambda row: row["order"])
    if any(row["id"] not in assigned for row in model["entities"]):
        sections.append(None)
    base_width = float(model.get("canvas", {}).get("width", 1200))
    node_gap, extra_gap = max(80.0, float(model.get("layout", {}).get("node_gap", 42))), float(model.get("layout", {}).get("rank_gap", 105))

    def build(width: float) -> tuple[dict[str, Any], dict[str, Any], float, float]:
        boxes, region_boxes = {}, {}
        y, margin, required_width = title_lines_and_top(model, width)[1], 70.0, width
        for region in sections:
            region_top = y
            members = [row for row in model["entities"] if (region is not None and localization.get(row["id"], {}).get("region") == region["id"]) or (region is None and row["id"] not in assigned)]
            rows: dict[int, list[dict[str, Any]]] = {}
            for entity in members:
                rows.setdefault(ranks[entity["id"]], []).append(entity)
            if region is not None:
                heading = METRICS.wrap(region["label"], width - 100, 16, styled_family(family(model), "700", "italic"))
                y += max(48.0, 28 + len(heading) * 21.6)
            first_center = None
            for rank in sorted(rows):
                ordered = sorted(rows[rank], key=lambda row: (ownership.get(row["id"], ""), row["id"]))
                specs = [(row, node_spec(row, model)) for row in ordered]
                required = sum(spec["width"] for _, spec in specs) + node_gap * max(0, len(specs) - 1) + 2 * margin
                required_width = max(required_width, required)
                total = sum(spec["width"] for _, spec in specs) + node_gap * max(0, len(specs) - 1)
                x, row_height = (max(width, required) - total) / 2, max(spec["height"] for _, spec in specs)
                for entity, spec in specs:
                    cy = y + row_height / 2
                    first_center = cy if first_center is None else first_center
                    loc = localization.get(entity["id"], {})
                    box = {"id": entity["id"], "x": x, "region": loc.get("region"), "placement": loc.get("placement")}
                    fit_node(box, spec, rank, y, row_height)
                    box["cy"] = round(cy, 3)
                    boxes[entity["id"]] = box
                    x += spec["width"] + node_gap
                y += row_height + (extra_gap if len(rows) > 1 else node_gap)
            if not rows:
                y += 55
            if region is not None:
                if region["kind"] == "membrane" and len(rows) != 1:
                    raise ValueError(f"Membrane region {region['id']} requires exactly one rank; found {len(rows)}")
                y += 30
                box = {"id": region["id"], "x": 35.0, "y": region_top, "width": width - 70.0, "height": y - region_top, "kind": region["kind"], "label": region["label"], "evidence": region["evidence"], "heading_lines": heading}
                if region["kind"] == "membrane":
                    box["membrane_y1"] = float(first_center) - 10
                    box["membrane_y2"] = float(first_center) + 10
                region_boxes[region["id"]] = box
            else:
                y += 30
        return boxes, region_boxes, required_width, y

    boxes, regions, required_width, y = build(base_width)
    width = base_width
    if required_width > width:
        warnings.append(f"Canvas width expanded from {width:g} to {required_width:g} to prevent node overlap")
        width = required_width
        boxes, regions, _, y = build(width)
    legends = legend_types(model)
    legend_y, rows_n = y + 15, math.ceil(max(1, len(legends)) / 4)
    height = max(float(model.get("canvas", {}).get("height", 760)), legend_y + 65 * rows_n + 45)
    return {"schema_version": "biological-pathway-layout/v1", "created_at_utc": utc_now(), "width": width, "height": height, "nodes": boxes, "groups": group_boxes(model, boxes, 45), "regions": regions, "legend_types": legends, "legend_y": legend_y, "warnings": warnings}, warnings


def add_text(parent: ET.Element, x: float, y: float, lines: list[str], **attrs: Any) -> ET.Element:
    attrs.setdefault("font_family", DEFAULT_FONT)
    size = float(attrs.get("font_size", 16))
    font = str(attrs["font_family"])
    text = ET.SubElement(parent, q("text"), {"x": f"{x:g}", "y": f"{y:g}", **{key.replace("_", "-"): str(value) for key, value in attrs.items()}})
    for index, line in enumerate(lines):
        ET.SubElement(text, q("tspan"), {"x": f"{x:g}", "dy": "0" if index == 0 else f"{size * 1.35:g}"}).text = line
    anchor = str(attrs.get("text_anchor", "start"))
    METRICS.add_to(parent, text, x, y, lines, anchor, styled_family(font, attrs.get("font_weight"), attrs.get("font_style")))
    return text


def marker_defs(defs: ET.Element, symbols: dict[str, Any], palette: dict[str, str] | None = None) -> None:
    palette = palette or symbols["palette"]
    for name, spec in symbols["relations"].items():
        color, marker_type = palette.get(name, palette["unknown"]), spec["marker"]
        if marker_type == "none":
            continue
        marker = ET.SubElement(defs, q("marker"), {"id": f"{marker_type}-{name}", "viewBox": "0 0 12 12", "refX": "10" if marker_type == "arrow" else "2", "refY": "6", "markerWidth": "14", "markerHeight": "14", "markerUnits": "userSpaceOnUse", "orient": "auto-start-reverse"})
        if marker_type == "arrow":
            ET.SubElement(marker, q("path"), {"d": "M 0 0 L 12 6 L 0 12 z", "fill": color})
        else:
            ET.SubElement(marker, q("path"), {"d": "M 2 0 L 2 12", "stroke": color, "stroke-width": "3"})


def edge_label(parent: ET.Element, x: float, y: float, label: str, color: str, font: str) -> None:
    lines = METRICS.wrap(str(label), 220, 14, font)
    rect_placeholder = ET.SubElement(parent, q("rect"), {"data-role": "edge-label-background", "fill": "#FFFFFF"})
    text = add_text(parent, x, y, lines, data_role="edge-label", text_anchor="middle", fill=color, font_size="14", font_family=font)
    rect_placeholder.set("x", f"{float(text.get('data-bbox-x')) - 7:g}")
    rect_placeholder.set("y", f"{float(text.get('data-bbox-y')) - 5:g}")
    rect_placeholder.set("width", f"{float(text.get('data-bbox-width')) + 14:g}")
    rect_placeholder.set("height", f"{float(text.get('data-bbox-height')) + 10:g}")


def render(model: dict[str, Any], layout: dict[str, Any], symbols: dict[str, Any], resolved_charts: list[dict[str, Any]] | None = None) -> ET.ElementTree:
    palette = palette_for_model(model, symbols)
    font = family(model)
    root = ET.Element(q("svg"), {"width": f"{layout['width']:g}", "height": f"{layout['height']:g}", "viewBox": f"0 0 {layout['width']:g} {layout['height']:g}", "role": "img", "aria-label": model["title"], "data-schema-version": SCHEMA_VERSION, "data-case-id": str(model["case_id"]), "data-model-sha256": json_sha256(model), "data-layout-engine": "apparatus-measured-text/v2"})
    defs = ET.SubElement(root, q("defs"))
    marker_defs(defs, symbols, palette)
    ET.SubElement(root, q("rect"), {"id": "background", "x": "0", "y": "0", "width": "100%", "height": "100%", "fill": palette["background"]})
    add_text(root, 45, 48, METRICS.wrap(model["title"], layout["width"] - 90, 25, styled_family(font, "700")), id="figure-title", fill=palette["text"], font_size="25", font_weight="700", font_family=font)
    regions_layer = ET.SubElement(root, q("g"), {"id": "layer-regions", "data-layer": "regions"})
    for region_id, box in layout.get("regions", {}).items():
        group = ET.SubElement(regions_layer, q("g"), {"id": f"region-{region_id}", "data-region-id": region_id, "data-region-kind": box["kind"], "data-evidence": evidence_attr(box["evidence"])})
        ET.SubElement(group, q("rect"), {"data-role": "region-box", "x": f"{box['x']:g}", "y": f"{box['y']:g}", "width": f"{box['width']:g}", "height": f"{box['height']:g}", "rx": "8", "fill": "#f7fafc" if box["kind"] in {"compartment", "stage", "zone"} else "#fff8e8", "stroke": "#aab5c2", "stroke-width": "1.2", "stroke-dasharray": "7,4" if box["kind"] in {"compartment", "stage", "zone"} else "none"})
        add_text(group, box["x"] + 15, box["y"] + 25, box.get("heading_lines") or METRICS.wrap(box["label"], box["width"] - 30, 16, styled_family(font, "700", "italic")), data_role="region-label", fill=palette["muted"], font_size="16", font_weight="700", font_style="italic", font_family=font)
        if box["kind"] == "membrane":
            for position, key in ((1, "membrane_y1"), (2, "membrane_y2")):
                ET.SubElement(group, q("line"), {"data-role": "membrane-line", "data-line-position": str(position), "x1": f"{box['x'] + 12:g}", "x2": f"{box['x'] + box['width'] - 12:g}", "y1": f"{box[key]:g}", "y2": f"{box[key]:g}", "stroke": "#9b7b43", "stroke-width": "4", "stroke-linecap": "round"})
    groups_layer = ET.SubElement(root, q("g"), {"id": "layer-groups", "data-layer": "groups"})
    for group in model.get("groups", []):
        box = layout["groups"][group["id"]]
        node = ET.SubElement(groups_layer, q("g"), {"id": f"group-{group['id']}", "data-group-id": group["id"], "data-members": json.dumps(group["members"]), "data-evidence": evidence_attr(group["evidence"])})
        ET.SubElement(node, q("rect"), {"data-role": "group-box", "x": f"{box['x']:g}", "y": f"{box['y']:g}", "width": f"{box['width']:g}", "height": f"{box['height']:g}", "rx": "12", "fill": palette["group_fill"], "stroke": palette["group_stroke"], "stroke-width": "1.5", "stroke-dasharray": "6,4"})
        add_text(node, box["x"] + 12, box["y"] + 23, METRICS.wrap(group["label"], box["width"] - 24, 15, styled_family(font, "600")), data_role="group-label", fill=palette["muted"], font_size="15", font_weight="600", font_family=font)
    edges_layer = ET.SubElement(root, q("g"), {"id": "layer-relations", "data-layer": "relations"})
    nodes_layer = ET.SubElement(root, q("g"), {"id": "layer-entities", "data-layer": "entities"})
    pair_counts: dict[tuple[str, str], int] = {}
    for row in model.get("relations", []):
        key = tuple(sorted((row["source"], row["target"])))
        pair_counts[key] = pair_counts.get(key, 0) + 1
    pair_seen: dict[tuple[str, str], int] = {}
    entity_map = {row["id"]: row for row in model["entities"]}
    for relation in model.get("relations", []):
        effective_source, effective_target = semantic_endpoints(relation)
        src_box, dst_box = layout["nodes"][effective_source], layout["nodes"][effective_target]
        visual_type = "unknown" if relation["direction"] == "unknown" else relation["type"]
        spec, color = symbols["relations"][visual_type], palette[visual_type]
        edge = ET.SubElement(edges_layer, q("g"), {"id": f"edge-{relation['id']}", "data-relation-id": relation["id"], "data-source": relation["source"], "data-target": relation["target"], "data-type": relation["type"], "data-direction": relation["direction"], "data-mechanism": str(relation.get("mechanism", "")), "data-source-port": str(relation.get("source_port", "")), "data-target-port": str(relation.get("target_port", "")), "data-medium": str(relation.get("medium", "")), "data-route": str(relation.get("route", "")), "data-evidence": evidence_attr(relation["evidence"])})
        if relation["source"] == relation["target"]:
            x1, y1 = src_box["x"] + src_box["width"], src_box["cy"] - 15
            x2, y2 = src_box["x"] + src_box["width"], src_box["cy"] + 15
            d = f"M {x1:g} {y1:g} C {x1+90:g} {y1-45:g}, {x2+90:g} {y2+45:g}, {x2:g} {y2:g}"
            geometry = ET.SubElement(edge, q("path"), {"data-role": "edge-geometry", "d": d, "fill": "none", "stroke": color, "stroke-width": "2", "data-x1": f"{x1:g}", "data-y1": f"{y1:g}", "data-x2": f"{x2:g}", "data-y2": f"{y2:g}"})
        else:
            src_port = next((row for row in entity_map[effective_source].get("ports", []) if row["id"] == relation.get("source_port")), None)
            dst_port = next((row for row in entity_map[effective_target].get("ports", []) if row["id"] == relation.get("target_port")), None)
            p1 = port_position(src_box, src_port) if src_port else border_point((src_box["cx"], src_box["cy"]), (dst_box["cx"], dst_box["cy"]), src_box)
            p2 = port_position(dst_box, dst_port) if dst_port else border_point((dst_box["cx"], dst_box["cy"]), (src_box["cx"], src_box["cy"]), dst_box)
            pair_key = tuple(sorted((relation["source"], relation["target"])))
            pair_index = pair_seen.get(pair_key, 0)
            pair_seen[pair_key] = pair_index + 1
            if relation.get("route") in {"outer_left", "outer_right"}:
                route_x = 20.0 if relation["route"] == "outer_left" else layout["width"] - 20.0
                d1, d2 = p1[1] + 35.0, p2[1] - 35.0
                d = f"M {p1[0]:g} {p1[1]:g} L {p1[0]:g} {d1:g} L {route_x:g} {d1:g} L {route_x:g} {d2:g} L {p2[0]:g} {d2:g} L {p2[0]:g} {p2[1]:g}"
                label_x = route_x + 45 if relation["route"] == "outer_left" else route_x - 45
                geometry = ET.SubElement(edge, q("path"), {"data-role": "edge-geometry", "d": d, "fill": "none", "stroke": color, "stroke-width": "2", "data-x1": f"{p1[0]:g}", "data-y1": f"{p1[1]:g}", "data-x2": f"{p2[0]:g}", "data-y2": f"{p2[1]:g}", "data-label-x": f"{label_x:g}", "data-label-y": f"{(d1+d2)/2:g}"})
            elif pair_counts[pair_key] > 1:
                dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                length = max(1.0, math.hypot(dx, dy))
                side = 1 if pair_index % 2 == 0 else -1
                orientation = 1 if effective_source < effective_target else -1
                offset = side * orientation * min(205.0, 100.0 + 25.0 * pair_index)
                px, py = -dy / length, dx / length
                c1, c2 = (p1[0] + dx * .33 + px * offset, p1[1] + dy * .33 + py * offset), (p1[0] + dx * .67 + px * offset, p1[1] + dy * .67 + py * offset)
                label_x, label_y = (p1[0] + p2[0]) / 2 + px * offset * 1.15, (p1[1] + p2[1]) / 2 + py * offset * 1.15
                d = f"M {p1[0]:g} {p1[1]:g} C {c1[0]:g} {c1[1]:g}, {c2[0]:g} {c2[1]:g}, {p2[0]:g} {p2[1]:g}"
                geometry = ET.SubElement(edge, q("path"), {"data-role": "edge-geometry", "d": d, "fill": "none", "stroke": color, "stroke-width": "2", "data-x1": f"{p1[0]:g}", "data-y1": f"{p1[1]:g}", "data-x2": f"{p2[0]:g}", "data-y2": f"{p2[1]:g}", "data-label-x": f"{label_x:g}", "data-label-y": f"{label_y:g}"})
            else:
                route = stub_route(p1, p2, connection_normal(src_box, src_port, p1), connection_normal(dst_box, dst_port, p2), src_box, dst_box)
                geometry = ET.SubElement(edge, q("path"), {"data-role": "edge-geometry", "d": route, "fill": "none", "stroke": color, "stroke-width": "2", "data-x1": f"{p1[0]:g}", "data-y1": f"{p1[1]:g}", "data-x2": f"{p2[0]:g}", "data-y2": f"{p2[1]:g}"})
        if spec["dash"]:
            geometry.set("stroke-dasharray", spec["dash"])
        if relation["direction"] not in {"undirected", "unknown"} and spec["marker"] != "none":
            geometry.set("marker-end", f"url(#{spec['marker']}-{visual_type})")
            if relation["direction"] == "bidirectional":
                geometry.set("marker-start", f"url(#{spec['marker']}-{visual_type})")
        label = "?" if relation["direction"] == "unknown" else relation.get("label")
        if label:
            if relation["source"] == relation["target"]:
                lx, ly = src_box["x"] + src_box["width"] + 72, src_box["cy"]
            else:
                lx = float(geometry.get("data-label-x", geometry.get("data-x1", geometry.get("x1", "0"))))
                ly = float(geometry.get("data-label-y", geometry.get("data-y1", geometry.get("y1", "0"))))
                if geometry.get("data-label-x") is None:
                    lx = (lx + float(geometry.get("data-x2", geometry.get("x2", "0")))) / 2
                    ly = (ly + float(geometry.get("data-y2", geometry.get("y2", "0")))) / 2 - 16
                    if geometry.tag == q("line"):
                        if abs(float(geometry.get("x2")) - float(geometry.get("x1"))) < 1:
                            lx += 65
                        elif abs(float(geometry.get("y2")) - float(geometry.get("y1"))) < 1:
                            ly -= 14
            edge_label(edge, lx, ly, label, color, font)
    for entity in model["entities"]:
        box = layout["nodes"][entity["id"]]
        style = dict(entity.get("style", {}))
        if entity.get("color"):
            style.setdefault("fill", entity["color"])
        loc = next((row for row in model.get("localizations", []) if row["entity"] == entity["id"]), {})
        node = ET.SubElement(nodes_layer, q("g"), {"id": f"node-{entity['id']}", "data-node-id": entity["id"], "data-label": entity["label"], "data-entity-kind": entity["kind"], "data-step": "" if entity.get("step") is None else str(entity["step"]), "data-aliases": json.dumps([row["name"] for row in entity.get("aliases", [])], ensure_ascii=False), "data-region-id": str(loc.get("region", "")), "data-placement": str(loc.get("placement", "")), "data-evidence": evidence_attr(entity["evidence"])})
        ET.SubElement(node, q("rect"), {"data-role": "node-box", "x": f"{box['x']:g}", "y": f"{box['y']:g}", "width": f"{box['width']:g}", "height": f"{box['height']:g}", "rx": "10", "fill": style.get("fill", palette["node_fill"]), "stroke": style.get("stroke", palette["node_stroke"]), "stroke-width": "1.8"})
        add_text(node, box["x"] + box["width"] / 2, float(box["y"]) + float(box["title_start"]), box["lines"], data_role="node-label", text_anchor="middle", fill=palette["text"], font_size=str(box["label_font_size"]), font_style="italic" if entity["kind"] == "gene" else "normal", font_family=font)
        if entity.get("step") is not None:
            add_text(node, float(box["x"]) + 10, float(box["y"]) + 18, [f"Step {entity['step']}"], data_role="node-step", fill=palette["muted"], font_size="11", font_weight="700", font_family=font)
        for port in entity.get("ports", []):
            px, py = port_position(box, port)
            ET.SubElement(node, q("circle"), {"data-role": "port-marker", "data-port-id": port["id"], "data-port-label": port["label"], "data-port-side": port["side"], "data-offset": f"{float(port['offset']):g}", "data-port-direction": str(port.get("direction", "")), "data-evidence": evidence_attr(port["evidence"]), "cx": f"{px:g}", "cy": f"{py:g}", "r": "4.5", "fill": "#FFFFFF", "stroke": palette["node_stroke"], "stroke-width": "1.8"})
        next_y = float(box["y"]) + float(box["port_start"])
        for port_info in box.get("port_lines", []):
            text = add_text(node, float(box["x"]) + 14, next_y, port_info["lines"], data_role="port-label", data_port_id=port_info["id"], data_port_label=port_info["label"], fill=palette["muted"], font_size="11", font_family=font)
            next_y += len(port_info["lines"]) * 14.85 + 4
    legend = ET.SubElement(root, q("g"), {"id": "layer-legend", "data-layer": "legend", "data-legend-types": json.dumps(layout["legend_types"])})
    legend_heading = METRICS.wrap(str(model.get("legend_title") or "Relation legend"), layout["width"] - 90, 14, styled_family(font, "700"))
    header_delta = (len(legend_heading) - 1) * 18.9
    add_text(legend, 45, layout["legend_y"], legend_heading, data_role="legend-title", fill=palette["muted"], font_size="14", font_weight="700", font_family=font)
    layout["height"] = max(layout["height"], layout["legend_y"] + 70 + 45 * math.ceil(max(1, len(layout["legend_types"])) / 4) + header_delta)
    root.set("height", f"{layout['height']:g}")
    root.set("viewBox", f"0 0 {layout['width']:g} {layout['height']:g}")
    for index, relation_type in enumerate(layout["legend_types"]):
        row, col = divmod(index, 4)
        x, y = 45 + col * 270, layout["legend_y"] + 35 + header_delta + row * 45
        spec, color = symbols["relations"][relation_type], palette[relation_type]
        line = ET.SubElement(legend, q("line"), {"data-relation-type": relation_type, "x1": f"{x}", "y1": f"{y-5}", "x2": f"{x+45}", "y2": f"{y-5}", "stroke": color, "stroke-width": "2"})
        if spec["dash"]:
            line.set("stroke-dasharray", spec["dash"])
        if spec["marker"] != "none":
            line.set("marker-end", f"url(#{spec['marker']}-{relation_type})")
        if relation_type == "unknown":
            add_text(legend, x + 22, y, ["?"], text_anchor="middle", fill=color, font_size="14", stroke="#FFFFFF", stroke_width="3", paint_order="stroke", font_family=font)
        add_text(legend, x + 58, y, METRICS.wrap(spec["legend"], 194, 14, font), data_role="legend-entry-label", fill=palette["text"], font_size="14", font_family=font)
    if resolved_charts:
        captions = 35 + 45 * math.ceil(max(1, len(layout["legend_types"])) / 4) + header_delta
        chart_y = layout["legend_y"] + captions + 42
        chart_layer, bounds = render_charts(resolved_charts, 70.0, chart_y, layout["width"] - 140, add_text, METRICS.width, METRICS.wrap, font, palette, q)
        root.append(chart_layer)
        layout["chart_bounds"] = bounds
        layout["height"] = max(float(layout["height"]), bounds["bottom"] + 35)
        root.set("height", f"{layout['height']:g}")
        root.set("viewBox", f"0 0 {layout['width']:g} {layout['height']:g}")
    if layout["width"] > 5000 or layout["height"] > 6000 or layout["width"] * layout["height"] > 12000000:
        raise ValueError("Bounded SVG canvas exceeded; split panels explicitly rather than risk a huge unreadable raster")
    audit = METRICS.audit()
    metadata = ET.SubElement(root, q("metadata"), {"id": "font-layout-audit", "data-ok": str(audit["ok"]).lower()})
    metadata.text = json.dumps(audit, ensure_ascii=False, separators=(",", ":"))
    root.set("data-font-audit-ok", str(audit["ok"]).lower())
    layout["font_audit"] = audit
    return ET.ElementTree(root)


def node_content_for_box(entity: dict[str, Any], model: dict[str, Any], font_size: float, width: float, height: float) -> dict[str, Any]:
    """Reflow inside an unchanged node box; reject content that needs global layout."""
    base_font = family(model)
    label_font = styled_family(base_font, style="italic" if entity.get("kind") == "gene" else "normal")
    lines = METRICS.wrap(entity["label"], width - 30, font_size, label_font)
    ports = [{"id": port["id"], "label": port["label"], "lines": METRICS.wrap(display_port_label(port), width - 28, 11, base_font)} for port in entity.get("ports", [])]
    body_geometry = title_geometry(lines, font_size, label_font, entity.get("step") is not None, width, bool(ports))
    title_start, port_start = body_geometry["title_start"], body_geometry["port_start"]
    tight = METRICS.bbox(lines, font_size, label_font, width/2, title_start, "middle")
    if tight["x"] < 4 or tight["x"] + tight["width"] > width - 4 or tight["y"] < 4:
        raise ValueError("Bounded local edit puts actual glyph bounds outside the node box; re-render instead of clipping text")
    needed = port_start + sum(len(row["lines"]) * 14.85 + 4 for row in ports) + 16
    if needed > height + 1e-6:
        raise ValueError("Bounded local edit would overflow the current node box; re-render the edited model to reflow nodes, regions and connections")
    return {"lines": lines, "ports": ports, "width": width, "height": height, "font_size": font_size, "title_start": title_start, "port_start": port_start}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    parser.add_argument("--out", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--source-index", help="Required for datasets/charts; uses the same checked index as model_check")
    args = parser.parse_args()
    model = load_json(args.model)
    if model.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Expected {SCHEMA_VERSION}")
    for collection in ("entities", "relations", "groups"):
        for row in model.get(collection, []):
            if not row.get("evidence"):
                raise ValueError(f"Refusing to render {collection} item without evidence: {row.get('id')}")
    if not model.get("entities"):
        raise ValueError("At least one evidenced entity is required")
    data = resolve_charts(model, load_json(args.source_index) if args.source_index else None)
    if data["errors"]:
        raise ValueError("Dataset/chart validation failed: " + json.dumps(data["errors"][:8], ensure_ascii=False))
    symbols = load_json(Path(__file__).resolve().parent.parent / "symbols" / "symbols.json")
    layout, warnings = make_biological_layout(model)
    tree = render(model, layout, symbols, data["charts"])
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(tree, space="  ")
    tree.write(out, encoding="utf-8", xml_declaration=True)
    layout["svg"] = str(out.resolve())
    layout["charts"] = {"count": len(data["charts"]), "point_count": sum(row["point_count"] for row in data["charts"]), "completion_blockers": data["completion_blockers"]}
    layout["warnings"] = list(warnings) + data["warnings"]
    dump_json(args.report, layout)
    print(json.dumps({"svg": str(out.resolve()), "width": layout["width"], "height": layout["height"], "warnings": layout["warnings"], "font_audit_ok": layout["font_audit"]["ok"], "charts": layout["charts"]["count"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
