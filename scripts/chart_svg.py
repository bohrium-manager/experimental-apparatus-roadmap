#!/usr/bin/env python3
"""Render resolved experimental-apparatus charts as native editable SVG nodes.

This module consumes only :func:`chart_data.resolve_charts` records.  It never
opens files, fabricates observations, aggregates rows, or infers statistics.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from typing import Any, Callable

from common import issue
from text_layout import styled_family

SERIES_COLORS = ("#2166AC", "#B2182B", "#008837", "#7B3294", "#D97706", "#4D4D4D")
SERIES_DASHES = (None, "7,4", "3,3", "9,3,2,3", "5,4", "2,2")


def _fmt(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("Non-finite SVG coordinate")
    if abs(value) < 0.0000000005:
        value = 0.0
    return f"{value:.9g}"


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _role(element: ET.Element) -> str | None:
    return element.get("data-role")


def _descendants(element: ET.Element, role: str | None = None) -> list[ET.Element]:
    return [row for row in element.iter() if row is not element and (role is None or _role(row) == role)]


def _wrap(wrap_fn: Callable[..., list[str]], text: str, max_width: float, size: float, family: str) -> list[str]:
    lines = wrap_fn(text, max(12.0, max_width), size, family)
    return lines if isinstance(lines, list) and lines else [text]


def _display_unit(label: str, unit: str) -> str:
    return f"{label} [{unit}]" if unit else label


def _nice_ticks(low: float, high: float, target: int = 5) -> list[float]:
    """Layout-only ticks derived from an already validated numerical domain."""
    if not math.isfinite(low) or not math.isfinite(high):
        return []
    if high < low:
        low, high = high, low
    if math.isclose(low, high, rel_tol=0.0, abs_tol=1e-12):
        delta = max(abs(low) * 0.1, 1.0)
        low, high = low - delta, high + delta
    raw_step = (high - low) / max(2, target - 1)
    if not math.isfinite(raw_step) or raw_step <= 0:
        raise ValueError("Chart domain cannot generate finite SVG tick intervals; use explicit source-supported units or another supported chart specification")
    magnitude = 10.0 ** math.floor(math.log10(raw_step))
    normalized = raw_step / magnitude
    if normalized <= 1:
        nice = 1.0
    elif normalized <= 2:
        nice = 2.0
    elif normalized <= 2.5:
        nice = 2.5
    elif normalized <= 5:
        nice = 5.0
    else:
        nice = 10.0
    step = nice * magnitude
    first = math.ceil((low - step * 1e-10) / step)
    last = math.floor((high + step * 1e-10) / step)
    ticks = [first * step + index * step for index in range(max(0, last - first + 1))]
    # A pathological tiny/huge interval must not generate thousands of SVG nodes.
    if len(ticks) > 11:
        stride = math.ceil(len(ticks) / 11)
        ticks = ticks[::stride]
    return ticks


def _domain(values: list[float], include_zero: bool = False) -> tuple[float, float]:
    low, high = min(values), max(values)
    if include_zero:
        low, high = min(low, 0.0), max(high, 0.0)
    close = math.isclose(low, high, rel_tol=0.0, abs_tol=1e-12)
    if close:
        padding = max(abs(low) * 0.1, 1.0)
        low, high = low - padding, high + padding
    else:
        padding = (high - low) * 0.025
        low = low if include_zero and low == 0 else low - padding
        high = high if include_zero and high == 0 else high + padding
    if not math.isfinite(low) or not math.isfinite(high) or not math.isfinite(high - low) or high <= low:
        raise ValueError("Data and reported error bounds cannot be represented by this finite SVG domain")
    return low, high


def _point_attrs(point: dict[str, Any]) -> dict[str, str]:
    attrs = {
        "data-point-key": str(point["point_key"]),
        "data-source": str(point["source"]),
        "data-source-path": str(point["source_path"]),
        "data-source-input-path": str(point["source_input_path"]),
        "data-source-sha256": str(point["source_sha256"]),
        "data-row": str(point["row"]),
        "data-line-end": str(point["line_end"]),
        "data-label-column": str(point["label_column"]),
        "data-x-column": str(point["x_column"]),
        "data-y-column": str(point["y_column"]),
        "data-label-raw": str(point["label_raw"]),
        "data-x-raw": str(point["x_raw"]),
        "data-y-raw": str(point["y_raw"]),
        "data-x-value": "" if point.get("x_value") is None else _fmt(point["x_value"]),
        "data-y-value": _fmt(point["y_value"]),
        "data-kind": "source-observation",
        "data-series": str(point["series"]),
        "data-series-raw": "" if point.get("series_raw") is None else str(point["series_raw"]),
        "data-source-cell": f"{point['source']}!row={point['row']};x={point['x_column']};y={point['y_column']}",
    }
    for role in ("error_plus", "error_minus"):
        column = point.get(f"{role}_column")
        raw = point.get(f"{role}_raw")
        value = point.get(f"{role}_value")
        attrs[f"data-{role.replace('_', '-')}-column"] = "" if column is None else str(column)
        attrs[f"data-{role.replace('_', '-')}-raw"] = "" if raw is None else str(raw)
        attrs[f"data-{role.replace('_', '-')}-value"] = "" if value is None else _fmt(value)
    return attrs


def _source_text(chart: dict[str, Any]) -> str:
    return f"source {chart['source']}: {chart['source_path']} · sha256 {chart['source_sha256']}"


def _legend_text(chart: dict[str, Any], series: dict[str, Any]) -> str:
    if chart.get("series_by"):
        return f"{chart['series_by']} = {series['label']} · {chart['y_label']}"
    return f"{chart['y_label']} · {series['points'][0]['y_column']}"


def _draw_error(
    group: ET.Element, q: Callable[[str], str], point: dict[str, Any], px: float,
    plus_py: float, minus_py: float, point_py: float, color: str,
) -> None:
    attrs = _point_attrs(point)
    half_cap = 4.0
    ET.SubElement(group, q("line"), {
        "data-role": "chart-error-connector", **attrs,
        "x1": _fmt(px), "x2": _fmt(px), "y1": _fmt(plus_py), "y2": _fmt(minus_py),
        "stroke": color, "stroke-width": "1.1",
    })
    for role, py in (("chart-error-plus", plus_py), ("chart-error-minus", minus_py)):
        ET.SubElement(group, q("line"), {
            "data-role": role, **attrs,
            "x1": _fmt(px - half_cap), "x2": _fmt(px + half_cap), "y1": _fmt(py), "y2": _fmt(py),
            "stroke": color, "stroke-width": "1.4",
        })
    # Separate explicit physical-bound coordinates make the connector editable
    # without interpreting either cap as a measured observation.
    connector = list(group)[-3]
    connector.set("data-observation-y", _fmt(point_py))


def render_charts(
    resolved_charts: list[dict[str, Any]], x: float, y: float, available_width: float,
    add_text: Callable[..., ET.Element], width_fn: Callable[[str, float, str], float],
    wrap_fn: Callable[[str, float, float, str], list[str]], font_family: str,
    palette: dict[str, str], q: Callable[[str], str],
) -> tuple[ET.Element, dict[str, float]]:
    """Append charts below the main figure; return ``(layer, bounds)``.

    ``bounds`` contains canvas-relative ``x/y/width/height/bottom``.  All chart
    geometry is native SVG, with raw source values separate from layout floats.
    """
    layer = ET.Element(q("g"), {"id": "layer-charts", "data-layer": "charts"})
    cursor_y = float(y)
    safe_width = max(220.0, float(available_width))
    if not resolved_charts:
        return layer, {"x": float(x), "y": float(y), "width": float(available_width), "height": 0.0, "bottom": float(y)}
    text_color = palette.get("text", "#172033")
    muted = palette.get("muted", "#5B6474")
    panel_fill = palette.get("background", "#FFFFFF")
    axis_color = palette.get("node_stroke", "#34495E")
    for chart_index, chart in enumerate(resolved_charts):
        panel_width = min(float(chart["width"]), safe_width)
        panel_width = max(220.0, panel_width)
        left = float(x)
        top = cursor_y + (24.0 if chart_index else 0.0)
        group = ET.SubElement(layer, q("g"), {
            "data-chart-id": str(chart["id"]), "data-chart-kind": str(chart["kind"]),
            "data-chart-point-count": str(chart["point_count"]),
            "data-chart-series-count": str(chart["series_count"]),
            "data-dataset": str(chart["dataset"]), "data-source": str(chart["source"]),
            "data-source-path": str(chart["source_path"]),
            "data-source-input-path": str(chart["source_input_path"]),
            "data-source-sha256": str(chart["source_sha256"]),
            "data-title": str(chart["title"]), "data-x-label": str(chart["x_label"]),
            "data-y-label": str(chart["y_label"]), "data-x-unit": str(chart["x_unit"]),
            "data-y-unit": str(chart["y_unit"]), "data-error-kind": str(chart["error_kind"]),
        })
        ET.SubElement(group, q("rect"), {
            "data-role": "chart-panel", "x": _fmt(left), "y": _fmt(top),
            "width": _fmt(panel_width), "height": _fmt(float(chart["height"])),
            "rx": "5", "fill": panel_fill, "stroke": palette.get("group_stroke", "#7A8699"),
            "stroke-width": "1",
        })
        panel = list(group)[0]
        title_lines = _wrap(wrap_fn, chart["title"], panel_width - 30, 15, styled_family(font_family, "700"))
        add_text(group, left + 15, top + 23, title_lines, data_role="chart-title", fill=text_color,
                 font_size="15", font_weight="700", font_family=font_family)
        title_bottom = top + 23 + 19 * (len(title_lines) - 1)

        legend_entries: list[tuple[str, str, int]] = []
        for series_index, series in enumerate(chart["series"]):
            legend_entries.append((_legend_text(chart, series), SERIES_COLORS[series_index % len(SERIES_COLORS)], series_index))
        if chart["has_error"]:
            legend_entries.append((f"error ({chart['error_kind']})", muted, -1))
        wrapped_legends: list[tuple[list[str], str, int]] = []
        for label, color, series_index in legend_entries:
            wrapped_legends.append((_wrap(wrap_fn, label, panel_width - 65, 10, font_family), color, series_index))
        legend_y = title_bottom + 19
        for lines, color, series_index in wrapped_legends:
            line = ET.SubElement(group, q("line"), {
                "data-role": "chart-legend-swatch", "x1": _fmt(left + 17), "x2": _fmt(left + 39),
                "y1": _fmt(legend_y - 3), "y2": _fmt(legend_y - 3), "stroke": color,
                "stroke-width": "2.5",
            })
            if series_index >= 0 and SERIES_DASHES[series_index % len(SERIES_DASHES)]:
                line.set("stroke-dasharray", str(SERIES_DASHES[series_index % len(SERIES_DASHES)]))
            add_text(group, left + 47, legend_y, lines, data_role="chart-legend", fill=color,
                     font_size="10", font_family=font_family)
            legend_y += 15 + 13 * (len(lines) - 1)

        all_points = chart["points"]
        y_values = [float(point["y_value"]) for point in all_points]
        if chart["has_error"]:
            y_values += [float(point["y_value"]) + float(point["error_plus_value"]) for point in all_points]
            y_values += [float(point["y_value"]) - float(point["error_minus_value"]) for point in all_points]
        y_low, y_high = _domain(y_values, include_zero=chart["kind"] == "bar")
        y_ticks = _nice_ticks(y_low, y_high)
        tick_labels = [_fmt(value) for value in y_ticks]
        measured_tick = max([width_fn(label, 10, font_family) for label in tick_labels] or [42.0])
        plot_left = left + min(110.0, max(62.0, measured_tick + 31.0))
        plot_right = left + panel_width - 18.0
        if plot_right <= plot_left + 40:
            plot_left = left + 58.0

        category_lines: list[list[str]] = []
        if chart["kind"] == "bar":
            band = (plot_right - plot_left) / max(1, len(all_points))
            for point in all_points:
                category_lines.append(_wrap(wrap_fn, point["label"], max(12.0, band - 3), 9, font_family))
        category_height = max([len(lines) for lines in category_lines] or [1])
        source_lines = _wrap(wrap_fn, _source_text(chart), panel_width - 30, 9, font_family)
        axis_label = _display_unit(chart["x_label"], chart["x_unit"])
        x_label_lines = _wrap(wrap_fn, axis_label, panel_width - 45, 11, font_family)
        needed_below = 12 * (category_height if chart["kind"] == "bar" else 1) + 18 + 15 * len(x_label_lines) + 13 * len(source_lines) + 14
        requested_bottom = top + float(chart["height"])
        plot_bottom = requested_bottom - needed_below
        plot_top = legend_y + 10
        if plot_bottom < plot_top + 95:
            plot_bottom = plot_top + 95
        panel_bottom = plot_bottom + needed_below
        panel.set("height", _fmt(panel_bottom - top))
        group.set("data-bounds", f"{_fmt(left)},{_fmt(top)},{_fmt(panel_width)},{_fmt(panel_bottom - top)}")

        plot_height = plot_bottom - plot_top
        plot_width = plot_right - plot_left

        def sy(value: float) -> float:
            return plot_bottom - (value - y_low) / (y_high - y_low) * plot_height

        if chart["kind"] == "bar" or (y_low <= 0 <= y_high):
            x_axis_y = sy(0.0)
        else:
            x_axis_y = plot_bottom
        ET.SubElement(group, q("line"), {
            "data-role": "chart-axis", "data-axis": "y", "x1": _fmt(plot_left), "x2": _fmt(plot_left),
            "y1": _fmt(plot_top), "y2": _fmt(plot_bottom), "stroke": axis_color, "stroke-width": "1.1",
        })
        ET.SubElement(group, q("line"), {
            "data-role": "chart-axis", "data-axis": "x", "x1": _fmt(plot_left), "x2": _fmt(plot_right),
            "y1": _fmt(x_axis_y), "y2": _fmt(x_axis_y), "stroke": axis_color, "stroke-width": "1.1",
        })
        if chart["kind"] == "bar":
            ET.SubElement(group, q("line"), {
                "data-role": "chart-zero-baseline", "data-kind": "layout-derived", "data-value": "0",
                "x1": _fmt(plot_left), "x2": _fmt(plot_right), "y1": _fmt(sy(0)), "y2": _fmt(sy(0)),
                "stroke": axis_color, "stroke-width": "1.2",
            })
        for tick, label in zip(y_ticks, tick_labels):
            py = sy(tick)
            ET.SubElement(group, q("line"), {
                "data-role": "chart-derived-tick", "data-kind": "layout-derived", "data-axis": "y",
                "data-value": label, "x1": _fmt(plot_left - 4), "x2": _fmt(plot_left),
                "y1": _fmt(py), "y2": _fmt(py), "stroke": axis_color, "stroke-width": "0.8",
            })
            add_text(group, plot_left - 7, py + 3, [label], data_role="chart-derived-tick",
                     data_kind="layout-derived", data_axis="y", data_value=label,
                     text_anchor="end", fill=muted, font_size="10", font_family=font_family)

        y_axis_text = _display_unit(chart["y_label"], chart["y_unit"])
        y_axis_lines = _wrap(wrap_fn, y_axis_text, max(35.0, plot_height - 10), 11, font_family)
        y_axis_x = left + 14
        y_axis_y = (plot_top + plot_bottom) / 2 + 4 * (len(y_axis_lines) - 1)
        add_text(group, y_axis_x, y_axis_y, y_axis_lines, data_role="chart-axis-label", data_axis="y",
                 text_anchor="middle", fill=text_color, font_size="11", font_family=font_family,
                 transform=f"rotate(-90 {_fmt(y_axis_x)} {_fmt(y_axis_y)})")

        if chart["kind"] == "bar":
            zero_y = sy(0.0)
            band = plot_width / max(1, len(all_points))
            bar_width = max(2.0, band * 0.62)
            for index, point in enumerate(all_points):
                value = float(point["y_value"])
                value_y = sy(value)
                px = plot_left + band * (index + 0.5)
                color = SERIES_COLORS[0]
                ET.SubElement(group, q("rect"), {
                    "data-role": "chart-bar", **_point_attrs(point),
                    "x": _fmt(px - bar_width / 2), "y": _fmt(min(value_y, zero_y)),
                    "width": _fmt(bar_width), "height": _fmt(abs(value_y - zero_y)),
                    "fill": color, "fill-opacity": "0.78", "stroke": color, "stroke-width": "0.8",
                })
                if chart["has_error"]:
                    plus_y = sy(value + float(point["error_plus_value"]))
                    minus_y = sy(value - float(point["error_minus_value"]))
                    _draw_error(group, q, point, px, plus_y, minus_y, value_y, axis_color)
                add_text(group, px, plot_bottom + 12, category_lines[index], data_role="chart-category-label",
                         data_kind="source-observation", data_point_key=point["point_key"],
                         text_anchor="middle", fill=text_color, font_size="9", font_family=font_family)
                if len(all_points) <= 12 and band >= 36:
                    value_label_y = value_y - 5 if value >= 0 else value_y + 12
                    add_text(group, px, value_label_y, [point["y_raw"]], data_role="chart-observation-label",
                             data_kind="source-observation", data_point_key=point["point_key"],
                             text_anchor="middle", fill=muted, font_size="9", font_family=font_family)
        else:
            x_values = [float(point["x_value"]) for point in all_points]
            x_low, x_high = _domain(x_values)
            x_ticks = _nice_ticks(x_low, x_high)

            def sx(value: float) -> float:
                return plot_left + (value - x_low) / (x_high - x_low) * plot_width

            for tick_index, tick in enumerate(x_ticks):
                px = sx(tick)
                label = _fmt(tick)
                anchor = "start" if tick_index == 0 else "end" if tick_index == len(x_ticks) - 1 else "middle"
                ET.SubElement(group, q("line"), {
                    "data-role": "chart-derived-tick", "data-kind": "layout-derived", "data-axis": "x",
                    "data-value": label, "x1": _fmt(px), "x2": _fmt(px),
                    "y1": _fmt(plot_bottom), "y2": _fmt(plot_bottom + 4), "stroke": axis_color, "stroke-width": "0.8",
                })
                add_text(group, px, plot_bottom + 15, [label], data_role="chart-derived-tick",
                         data_kind="layout-derived", data_axis="x", data_value=label,
                         text_anchor=anchor, fill=muted, font_size="10", font_family=font_family)
            for series_index, series in enumerate(chart["series"]):
                color = SERIES_COLORS[series_index % len(SERIES_COLORS)]
                coordinates = [(sx(float(point["x_value"])), sy(float(point["y_value"]))) for point in series["points"]]
                if chart["kind"] == "line" and len(coordinates) >= 2:
                    polyline_attrs = {
                        "data-role": "chart-line", "data-kind": "source-observation-connection",
                        "data-series": series["id"], "data-series-label": series["label"],
                        "data-point-count": str(len(coordinates)),
                        "points": " ".join(f"{_fmt(px)},{_fmt(py)}" for px, py in coordinates),
                        "fill": "none", "stroke": color, "stroke-width": "2",
                    }
                    dash = SERIES_DASHES[series_index % len(SERIES_DASHES)]
                    if dash:
                        polyline_attrs["stroke-dasharray"] = str(dash)
                    ET.SubElement(group, q("polyline"), polyline_attrs)
                for point, (px, py) in zip(series["points"], coordinates):
                    ET.SubElement(group, q("circle"), {
                        "data-role": "chart-point", **_point_attrs(point),
                        "cx": _fmt(px), "cy": _fmt(py), "r": "3.8", "fill": color,
                        "stroke": panel_fill, "stroke-width": "1",
                    })
                    if chart["has_error"]:
                        value = float(point["y_value"])
                        plus_y = sy(value + float(point["error_plus_value"]))
                        minus_y = sy(value - float(point["error_minus_value"]))
                        _draw_error(group, q, point, px, plus_y, minus_y, py, color)

        x_label_y = plot_bottom + 12 * (category_height if chart["kind"] == "bar" else 1) + 17
        add_text(group, (plot_left + plot_right) / 2, x_label_y, x_label_lines,
                 data_role="chart-axis-label", data_axis="x", text_anchor="middle",
                 fill=text_color, font_size="11", font_family=font_family)
        source_y = x_label_y + 15 * len(x_label_lines) + 2
        add_text(group, left + 15, source_y, source_lines, data_role="chart-source",
                 data_kind="source-literal", fill=muted, font_size="9", font_family=font_family)
        cursor_y = panel_bottom

    return layer, {"x": float(x), "y": float(y), "width": float(available_width), "height": cursor_y - float(y), "bottom": cursor_y}


def chart_readback(layer: ET.Element, resolved_charts: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Independently compare rendered source-cell attributes with resolved records.

    Returns ``{"errors": [...], "warnings": [...]}`` using ``common.issue``.
    It is intended for direct use by the main SVG verifier.
    """
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if layer.get("data-layer") != "charts":
        errors.append(issue("chart_layer_missing", "Expected a parent g with data-layer=charts"))
    groups = [row for row in layer.iter() if _tag(row) == "g" and row.get("data-chart-id")]
    by_id: dict[str, ET.Element] = {}
    for group in groups:
        chart_id = group.get("data-chart-id", "")
        if chart_id in by_id:
            errors.append(issue("chart_readback_duplicate", chart_id, chart_id=chart_id))
        by_id[chart_id] = group
    expected_by_id = {str(chart.get("id")): chart for chart in resolved_charts}
    for chart_id in sorted(set(expected_by_id) - set(by_id)):
        errors.append(issue("chart_readback_missing", chart_id, chart_id=chart_id))
    for chart_id in sorted(set(by_id) - set(expected_by_id)):
        errors.append(issue("chart_readback_extra", chart_id, chart_id=chart_id))
    raw_attributes = {
        "data-source": "source", "data-source-path": "source_path",
        "data-source-input-path": "source_input_path", "data-source-sha256": "source_sha256",
        "data-label-column": "label_column", "data-x-column": "x_column", "data-y-column": "y_column",
        "data-label-raw": "label_raw", "data-x-raw": "x_raw", "data-y-raw": "y_raw",
        "data-series": "series",
    }
    for chart_id, chart in expected_by_id.items():
        group = by_id.get(chart_id)
        if group is None:
            continue
        where = f"charts[{chart_id}]"
        if group.get("data-chart-kind") != chart.get("kind"):
            errors.append(issue("chart_readback_kind_mismatch", "Rendered chart kind differs", where))
        if group.get("data-chart-point-count") != str(chart.get("point_count")):
            errors.append(issue("chart_readback_count_mismatch", "data-chart-point-count differs", where))
        for attr, key in (("data-source", "source"), ("data-source-path", "source_path"),
                          ("data-source-sha256", "source_sha256"), ("data-title", "title"),
                          ("data-x-label", "x_label"), ("data-y-label", "y_label"),
                          ("data-x-unit", "x_unit"), ("data-y-unit", "y_unit"),
                          ("data-error-kind", "error_kind")):
            if group.get(attr) != str(chart.get(key)):
                errors.append(issue("chart_readback_chart_attribute_mismatch", f"{attr} differs", where, attribute=attr))
        role = "chart-bar" if chart["kind"] == "bar" else "chart-point"
        markers = _descendants(group, role)
        actual_by_key: dict[str, ET.Element] = {}
        for marker in markers:
            key = marker.get("data-point-key", "")
            if key in actual_by_key:
                errors.append(issue("chart_readback_point_duplicate", key, where))
            actual_by_key[key] = marker
        expected_points = {point["point_key"]: point for point in chart["points"]}
        if len(markers) != chart["point_count"] or set(actual_by_key) != set(expected_points):
            errors.append(issue("chart_readback_point_count_mismatch", "Rendered measured marks differ from resolved points", where, expected=chart["point_count"], actual=len(markers)))
        panels = _descendants(group, "chart-panel")
        panel = panels[0] if len(panels) == 1 else None
        if panel is None:
            errors.append(issue("chart_readback_panel_missing", "Chart requires one native panel rect", where))
        for key, point in expected_points.items():
            marker = actual_by_key.get(key)
            if marker is None:
                continue
            point_where = f"{where}.{key}"
            for attr, record_key in raw_attributes.items():
                if marker.get(attr) != str(point[record_key]):
                    errors.append(issue("chart_readback_source_mismatch", f"{attr} differs from resolved source cell", point_where, attribute=attr))
            if marker.get("data-row") != str(point["row"]):
                errors.append(issue("chart_readback_row_mismatch", "Physical source row differs", point_where))
            for attr, record_key in (("data-x-value", "x_value"), ("data-y-value", "y_value")):
                expected_value = point[record_key]
                actual_value = marker.get(attr)
                if expected_value is None:
                    if actual_value != "":
                        errors.append(issue("chart_readback_value_mismatch", f"{attr} should be empty for categorical x", point_where))
                    continue
                try:
                    actual_number = float(actual_value)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    actual_number = math.nan
                if not math.isfinite(actual_number) or not math.isclose(actual_number, float(expected_value), rel_tol=1e-7, abs_tol=1e-8):
                    errors.append(issue("chart_readback_value_mismatch", f"{attr} differs; inspect raw attribute for observation identity", point_where, attribute=attr))
            if marker.get("data-kind") != "source-observation":
                errors.append(issue("chart_readback_observation_kind", "Measured mark must be distinguished from layout-derived values", point_where))
            if panel is not None:
                try:
                    px = float(marker.get("x", marker.get("cx")))
                    py = float(marker.get("y", marker.get("cy")))
                    width = float(marker.get("width", 0))
                    height = float(marker.get("height", 0))
                    within = (float(panel.get("x")) - 0.01 <= px <= float(panel.get("x")) + float(panel.get("width")) + 0.01 and
                              float(panel.get("y")) - 0.01 <= py <= float(panel.get("y")) + float(panel.get("height")) + 0.01)
                    if not within or width < 0 or height < 0 or not all(math.isfinite(v) for v in (px, py, width, height)):
                        errors.append(issue("chart_readback_geometry_invalid", "Measured mark is outside its chart panel", point_where))
                except (TypeError, ValueError):
                    errors.append(issue("chart_readback_geometry_invalid", "Measured mark has non-numeric geometry", point_where))
            for bound_role, raw_key, column_key in (("chart-error-plus", "error_plus_raw", "error_plus_column"),
                                                    ("chart-error-minus", "error_minus_raw", "error_minus_column")):
                bounds = [row for row in _descendants(group, bound_role) if row.get("data-point-key") == key]
                if chart["has_error"]:
                    if len(bounds) != 1:
                        errors.append(issue("chart_readback_error_bound_missing", f"Expected one {bound_role}", point_where))
                    elif (bounds[0].get("data-error-plus-raw" if bound_role == "chart-error-plus" else "data-error-minus-raw") != str(point[raw_key]) or
                          bounds[0].get("data-error-plus-column" if bound_role == "chart-error-plus" else "data-error-minus-column") != str(point[column_key])):
                        errors.append(issue("chart_readback_error_bound_mismatch", "Error bound source cell differs", point_where))
                elif bounds:
                    errors.append(issue("chart_readback_unreported_error", "Error bars were rendered without reported error bounds", point_where))
        expected_lines = sum(1 for series in chart["series"] if len(series["points"]) >= 2) if chart["kind"] == "line" else 0
        actual_lines = len(_descendants(group, "chart-line"))
        if actual_lines != expected_lines:
            errors.append(issue("chart_readback_line_count_mismatch", "Native series polyline count differs", where, expected=expected_lines, actual=actual_lines))
        for tick in _descendants(group, "chart-derived-tick"):
            if tick.get("data-kind") != "layout-derived":
                errors.append(issue("chart_readback_tick_provenance", "Every numeric tick must be marked layout-derived", where))
    return {"errors": errors, "warnings": warnings}


__all__ = ["render_charts", "chart_readback"]
