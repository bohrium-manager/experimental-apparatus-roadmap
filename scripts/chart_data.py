#!/usr/bin/env python3
"""Resolve explicit model datasets/charts from hashed, indexed UTF-8 CSV files.

Only source cells named by ``select_rows`` are returned.  Decimal is used for
validation; floating point values in resolved records are geometry conveniences
and never replace the verbatim ``*_raw`` strings.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from common import issue, valid_id

ERROR_KINDS = {"none", "sd", "sem", "ci95", "absolute_interval", "range", "unspecified"}
CHART_KINDS = {"bar", "line", "scatter"}
UNKNOWN_UNITS = {"?", "unknown", "unk", "n/a", "na", "none", "null", "not stated", "unspecified"}
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MISSING = object()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _finite_float(value: Decimal) -> float | None:
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _decimal_cell(raw: Any) -> tuple[Decimal | None, float | None, str | None]:
    if not isinstance(raw, str) or not raw.strip():
        return None, None, "missing numeric cell"
    try:
        value = Decimal(raw.strip())
    except (InvalidOperation, ValueError):
        return None, None, "not a decimal numeric literal"
    if not value.is_finite():
        return None, None, "NaN and infinity are not observations"
    number = _finite_float(value)
    if number is None:
        return None, None, "outside finite SVG geometry range"
    return value, number, None


def _source_for(
    dataset: dict[str, Any], where: str, sources: dict[str, dict[str, Any]],
    files: list[dict[str, Any]] | None, errors: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], Path, bytes] | None:
    source_id = dataset.get("source")
    source = sources.get(source_id) if isinstance(source_id, str) else None
    if source is None:
        errors.append(issue("dataset_source_unknown", f"Unknown model source {source_id!r}", where))
        return None
    if files is None:
        errors.append(issue("dataset_source_index_required", "CSV data are never read without a source index", where, source=source_id))
        return None
    literal_path = source.get("path")
    if not isinstance(literal_path, str) or not literal_path:
        errors.append(issue("dataset_source_path_invalid", "The bound model source requires a literal path", where, source=source_id))
        return None
    expected_sha = source.get("sha256")
    if not isinstance(expected_sha, str) or not SHA256_RE.fullmatch(expected_sha):
        errors.append(issue("dataset_source_sha256_invalid", "The bound model source requires its SHA-256", where, source=source_id))
        return None
    matches = [row for row in files if isinstance(row, dict) and (row.get("path") == literal_path or row.get("input_path") == literal_path)]
    if len(matches) != 1:
        errors.append(issue("dataset_source_not_indexed", f"Expected one source-index file bound to {literal_path!r}; found {len(matches)}", where, source=source_id))
        return None
    record = matches[0]
    actual_name = record.get("input_path") or record.get("path")
    if not isinstance(actual_name, str) or not actual_name:
        errors.append(issue("dataset_source_file_missing", "Indexed CSV has no readable input_path/path", where))
        return None
    actual_path = Path(actual_name)
    if actual_path.suffix.lower() != ".csv" or Path(literal_path).suffix.lower() != ".csv":
        errors.append(issue("dataset_not_csv", "Datasets accept only literal .csv sources", where, path=literal_path))
        return None
    if record.get("status") != "ok":
        errors.append(issue("dataset_source_status_invalid", f"Indexed CSV status must be ok, got {record.get('status')!r}", where))
        return None
    indexed_sha = record.get("sha256")
    if not isinstance(indexed_sha, str) or indexed_sha.lower() != expected_sha.lower():
        errors.append(issue("dataset_index_hash_mismatch", "Model and source-index SHA-256 values differ", where))
        return None
    try:
        payload = actual_path.read_bytes()
    except (OSError, ValueError) as exc:
        errors.append(issue("dataset_source_read_failed", f"{type(exc).__name__}: {exc}", where))
        return None
    actual_sha = _sha256_bytes(payload)
    if actual_sha.lower() != expected_sha.lower():
        errors.append(issue("dataset_source_hash_mismatch", "CSV bytes changed after indexing/model declaration", where, expected_sha256=expected_sha, actual_sha256=actual_sha))
        return None
    return source, record, actual_path, payload


def _csv_records(payload: bytes, where: str, errors: list[dict[str, Any]]) -> tuple[list[str], dict[int, dict[str, Any]]] | None:
    try:
        text = payload.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        errors.append(issue("dataset_utf8_invalid", f"CSV is not valid UTF-8: {exc}", where))
        return None
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        records: list[tuple[int, int, list[str]]] = []
        previous_end = 0
        for values in reader:
            start = previous_end + 1
            end = reader.line_num
            previous_end = end
            records.append((start, end, values))
    except (csv.Error, UnicodeError) as exc:
        errors.append(issue("dataset_csv_invalid", f"Strict CSV parsing failed: {exc}", where))
        return None
    if not records:
        errors.append(issue("dataset_header_missing", "CSV has no header record", where))
        return None
    header_start, header_end, header = records[0]
    if header_start != 1:
        errors.append(issue("dataset_header_line_invalid", "CSV header must start at source line 1", where))
    if not header or any(not isinstance(cell, str) or not cell.strip() for cell in header):
        errors.append(issue("dataset_header_invalid", "Every CSV header cell must be non-empty", where))
        return None
    if len(set(header)) != len(header):
        errors.append(issue("dataset_header_duplicate", "CSV header names must be unique", where))
        return None
    by_start = {start: {"row": start, "line_end": end, "values": values} for start, end, values in records[1:]}
    return header, by_start


def _resolve_dataset(
    dataset: Any, pos: int, sources: dict[str, dict[str, Any]], files: list[dict[str, Any]] | None,
    errors: list[dict[str, Any]],
) -> dict[str, Any] | None:
    where = f"datasets[{pos}]"
    before = len(errors)
    if not isinstance(dataset, dict):
        errors.append(issue("dataset_shape", "Dataset must be an object", where))
        return None
    dataset_id = dataset.get("id")
    if not valid_id(dataset_id):
        errors.append(issue("dataset_id_invalid", "Dataset requires a stable id", where))
    bound = _source_for(dataset, where, sources, files, errors)
    if bound is None:
        return None
    source, record, actual_path, payload = bound
    parsed = _csv_records(payload, where, errors)
    if parsed is None:
        return None
    header, by_start = parsed
    header_end = 1
    # The parser keys subsequent records by their physical start line.  A
    # multi-line header is found by scanning the first non-header boundary.
    if by_start:
        header_end = min(by_start) - 1
    selected = dataset.get("select_rows", _MISSING)
    if selected is _MISSING or not isinstance(selected, list) or not selected:
        errors.append(issue("dataset_select_rows_required", "select_rows must explicitly list at least one physical CSV row", where))
        selected = []
    clean_rows: list[int] = []
    seen: set[int] = set()
    for row_pos, row in enumerate(selected):
        row_where = f"{where}.select_rows[{row_pos}]"
        if not isinstance(row, int) or isinstance(row, bool) or row <= header_end:
            errors.append(issue("dataset_row_invalid", "Row must be an integer below the header (physical line > header)", row_where, row=row))
            continue
        if row in seen:
            errors.append(issue("dataset_row_duplicate", "A selected source row cannot be repeated", row_where, row=row))
            continue
        seen.add(row)
        clean_rows.append(row)
    columns = dataset.get("columns")
    clean_columns: dict[str, str] = {}
    if not isinstance(columns, dict):
        errors.append(issue("dataset_columns_invalid", "columns must map label/x/y and optional error bounds", where))
        columns = {}
    for role in ("label", "x", "y"):
        column = columns.get(role)
        if not isinstance(column, str) or column not in header:
            errors.append(issue("dataset_column_missing", f"Required {role!r} column is absent from the CSV header", where, role=role, column=column))
        else:
            clean_columns[role] = column
    for role in ("error_plus", "error_minus"):
        column = columns.get(role)
        if column is None:
            continue
        if not isinstance(column, str) or column not in header:
            errors.append(issue("dataset_error_column_missing", f"Mapped {role!r} column is absent from the CSV header", where, role=role, column=column))
        else:
            clean_columns[role] = column
    if ("error_plus" in clean_columns) != ("error_minus" in clean_columns):
        errors.append(issue("dataset_error_bounds_incomplete", "error_plus and error_minus columns must be declared together", where))
    rows: list[dict[str, Any]] = []
    for row in clean_rows:
        source_row = by_start.get(row)
        if source_row is None:
            errors.append(issue("dataset_row_not_found", "Selected physical source row is not a CSV data-record start", where, row=row))
            continue
        values = source_row["values"]
        if len(values) != len(header):
            errors.append(issue("dataset_row_width_mismatch", f"Expected {len(header)} CSV cells, found {len(values)}", where, row=row))
            continue
        rows.append({"row": row, "line_end": source_row["line_end"], "values": dict(zip(header, values))})
    if len(errors) != before:
        return None
    return {
        "id": dataset_id,
        "source": source["id"],
        "source_path": source["path"],
        "source_input_path": record.get("input_path") or str(actual_path),
        "source_sha256": source["sha256"].lower(),
        "source_index_path": record.get("path"),
        "columns": clean_columns,
        "header": list(header),
        "select_rows": list(clean_rows),
        "rows": rows,
    }


def _text_field(chart: dict[str, Any], key: str, where: str, errors: list[dict[str, Any]], *, nonempty: bool = True) -> str:
    value = chart.get(key, _MISSING)
    if not isinstance(value, str) or (nonempty and not value.strip()):
        errors.append(issue("chart_text_field_invalid", f"{key} must be an explicit {'non-empty ' if nonempty else ''}string", f"{where}.{key}"))
        return ""
    return value


def _dimension(chart: dict[str, Any], key: str, where: str, errors: list[dict[str, Any]]) -> int | float:
    value = chart.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)) or value <= 0:
        errors.append(issue("chart_dimension_invalid", f"{key} must be a positive finite SVG px number", f"{where}.{key}"))
        return 320
    return value


def _validate_unit(chart: dict[str, Any], key: str, where: str, errors: list[dict[str, Any]]) -> str:
    value = _text_field(chart, key, where, errors, nonempty=False)
    if isinstance(value, str) and value.strip().casefold() in UNKNOWN_UNITS:
        errors.append(issue("chart_unit_unknown", "Unknown units cannot be presented as a physical unit; use an explicitly empty string only when appropriate", f"{where}.{key}", value=value))
    return value


def _resolve_chart(
    chart: Any, pos: int, datasets: dict[str, dict[str, Any]],
    errors: list[dict[str, Any]], warnings: list[dict[str, Any]],
    completion_blockers: list[dict[str, Any]],
) -> dict[str, Any] | None:
    del warnings  # Source/data problems are errors, never cosmetic warnings.
    where = f"charts[{pos}]"
    before = len(errors)
    blocker_before = len(completion_blockers)
    if not isinstance(chart, dict):
        errors.append(issue("chart_shape", "Chart must be an object", where))
        return None
    allowed_options = {"id", "kind", "dataset", "title", "x_label", "y_label", "x_unit", "y_unit", "width", "height", "error_kind", "series_by", "evidence"}
    for option in sorted(set(chart) - allowed_options):
        errors.append(issue("chart_option_unsupported", f"Unsupported chart option {option!r}; the native append-below chart does not silently ignore log axes, arbitrary placements or statistical transforms", f"{where}.{option}"))
    chart_id = chart.get("id")
    if not valid_id(chart_id):
        errors.append(issue("chart_id_invalid", "Chart requires a stable id", where))
    kind = chart.get("kind")
    if not isinstance(kind, str) or kind not in CHART_KINDS:
        errors.append(issue("chart_kind_unsupported", "Only bar, line, and scatter are supported", where, kind=kind))
        return None
    dataset_id = chart.get("dataset")
    dataset = datasets.get(dataset_id) if isinstance(dataset_id, str) else None
    if dataset is None:
        errors.append(issue("chart_dataset_unknown", f"Unknown or invalid dataset {chart.get('dataset')!r}", where))
        return None
    title = _text_field(chart, "title", where, errors)
    x_label = _text_field(chart, "x_label", where, errors)
    y_label = _text_field(chart, "y_label", where, errors)
    x_unit = _validate_unit(chart, "x_unit", where, errors)
    y_unit = _validate_unit(chart, "y_unit", where, errors)
    width = _dimension(chart, "width", where, errors)
    height = _dimension(chart, "height", where, errors)
    error_kind = chart.get("error_kind", _MISSING)
    if not isinstance(error_kind, str) or error_kind not in ERROR_KINDS:
        errors.append(issue("chart_error_kind_invalid", "Explicitly choose none/sd/sem/ci95/absolute_interval/range/unspecified", f"{where}.error_kind"))
    evidence = chart.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        errors.append(issue("chart_evidence_missing", "Chart requires source evidence", where))
    else:
        for evidence_pos, item in enumerate(evidence):
            if not isinstance(item, dict):
                errors.append(issue("chart_evidence_shape", "Chart evidence entries must be objects", f"{where}.evidence[{evidence_pos}]"))
        if not any(isinstance(item, dict) and item.get("source") == dataset["source"] for item in evidence):
            errors.append(issue("chart_evidence_source_mismatch", "At least one evidence entry must cite the dataset source", where, source=dataset["source"]))
    columns = dataset["columns"]
    has_error_columns = "error_plus" in columns and "error_minus" in columns
    if error_kind not in {"none", "unspecified"} and not has_error_columns:
        errors.append(issue("chart_error_bounds_required", "A specified error kind requires both error bound columns", where, error_kind=error_kind))
    if error_kind == "none" and has_error_columns:
        errors.append(issue("chart_error_columns_ignored", "error_kind=none cannot silently discard mapped error-bound columns; map none in the dataset or declare their actual meaning", where))
    series_by = chart.get("series_by")
    if series_by is not None:
        if kind not in {"line", "scatter"}:
            errors.append(issue("chart_series_by_unsupported", "series_by is supported only for line/scatter charts", where))
        if not isinstance(series_by, str) or series_by not in dataset["header"]:
            errors.append(issue("chart_series_column_missing", "series_by must name a real CSV column", where, series_by=series_by))
    grouped: dict[str, dict[str, Any]] = {}
    ordered_series: list[dict[str, Any]] = []
    point_count = 0
    for row in dataset["rows"]:
        row_number = row["row"]
        cells = row["values"]
        point_where = f"{where}.row[{row_number}]"
        series_raw = cells.get(series_by, "") if isinstance(series_by, str) else ""
        if isinstance(series_by, str) and not series_raw.strip():
            errors.append(issue("chart_series_missing", "Every multi-series row requires an explicit non-empty group", point_where))
        series_key = series_raw if isinstance(series_by, str) else columns["y"]
        if series_key not in grouped:
            item = {"id": f"series_{len(ordered_series) + 1}", "label": series_key, "series_raw": series_raw if isinstance(series_by, str) else None, "points": [], "point_count": 0}
            grouped[series_key] = item
            ordered_series.append(item)
        series = grouped[series_key]
        label_raw = cells.get(columns["label"])
        x_raw = cells.get(columns["x"])
        y_raw = cells.get(columns["y"])
        if not isinstance(label_raw, str) or not label_raw.strip():
            errors.append(issue("chart_label_missing", "The mapped label cell is missing or blank", point_where))
        if not isinstance(x_raw, str) or not x_raw.strip():
            errors.append(issue("chart_x_missing", "The mapped x cell is missing or blank", point_where))
        y_decimal, y_value, y_error = _decimal_cell(y_raw)
        if y_error:
            errors.append(issue("chart_y_invalid", y_error, point_where, column=columns["y"], raw=y_raw))
        x_decimal: Decimal | None = None
        x_value: float | None = None
        if kind in {"line", "scatter"}:
            x_decimal, x_value, x_error = _decimal_cell(x_raw)
            if x_error:
                errors.append(issue("chart_x_invalid", f"line/scatter x must be numeric: {x_error}", point_where, column=columns["x"], raw=x_raw))
        elif not isinstance(x_raw, str) or not x_raw.strip():
            errors.append(issue("chart_x_invalid", "bar requires a non-empty categorical or numeric literal x", point_where))
        error_plus_raw = cells.get(columns["error_plus"]) if has_error_columns else None
        error_minus_raw = cells.get(columns["error_minus"]) if has_error_columns else None
        plus_decimal = minus_decimal = None
        plus_value = minus_value = None
        if has_error_columns:
            plus_decimal, plus_value, plus_error = _decimal_cell(error_plus_raw)
            minus_decimal, minus_value, minus_error = _decimal_cell(error_minus_raw)
            if plus_error:
                errors.append(issue("chart_error_plus_invalid", plus_error, point_where, column=columns["error_plus"], raw=error_plus_raw))
            elif plus_decimal is not None and plus_decimal < 0 and error_kind != "absolute_interval":
                errors.append(issue("chart_error_margin_negative", "error_plus margin must be nonnegative", point_where, raw=error_plus_raw))
            if minus_error:
                errors.append(issue("chart_error_minus_invalid", minus_error, point_where, column=columns["error_minus"], raw=error_minus_raw))
            elif minus_decimal is not None and minus_decimal < 0 and error_kind != "absolute_interval":
                errors.append(issue("chart_error_margin_negative", "error_minus margin must be nonnegative", point_where, raw=error_minus_raw))
        if error_kind == "absolute_interval" and None not in (plus_decimal, minus_decimal, y_decimal):
            plus_margin = plus_decimal - y_decimal
            minus_margin = y_decimal - minus_decimal
            if plus_margin < 0 or minus_margin < 0:
                errors.append(issue("chart_absolute_bound_order", "Absolute source bounds must enclose the value; do not reinterpret them as symmetric deviations", point_where))
            else:
                plus_value, minus_value = float(plus_margin), float(minus_margin)
        point = {
            "point_key": f"{series['id']}:{len(series['points']) + 1}",
            "source": dataset["source"],
            "source_path": dataset["source_path"],
            "source_input_path": dataset["source_input_path"],
            "source_sha256": dataset["source_sha256"],
            "row": row_number,
            "line_end": row["line_end"],
            "label_column": columns["label"],
            "x_column": columns["x"],
            "y_column": columns["y"],
            "label_raw": label_raw,
            "x_raw": x_raw,
            "y_raw": y_raw,
            "label": label_raw.strip() if isinstance(label_raw, str) else "",
            "x_value": x_value,
            "y_value": y_value,
            "series_by": series_by,
            "series_raw": series_raw if isinstance(series_by, str) else None,
            "series": series["id"],
            "error_plus_column": columns.get("error_plus"),
            "error_minus_column": columns.get("error_minus"),
            "error_plus_raw": error_plus_raw,
            "error_minus_raw": error_minus_raw,
            "error_plus_value": plus_value,
            "error_minus_value": minus_value,
        }
        series["points"].append(point)
        series["point_count"] += 1
        point_count += 1
    if error_kind == "unspecified" and has_error_columns and not len(errors) - before:
        completion_blockers.append(issue(
            "chart_error_kind_unspecified",
            "Error bars are present but their statistical meaning is explicitly unspecified",
            where, chart_id=chart_id,
        ))
    if len(errors) != before:
        del completion_blockers[blocker_before:]
        return None
    for series in ordered_series:
        series["color_index"] = ordered_series.index(series)
    return {
        "id": chart_id, "kind": kind, "dataset": dataset["id"],
        "title": title, "x_label": x_label, "y_label": y_label,
        "x_unit": x_unit, "y_unit": y_unit,
        "width": width, "height": height,
        "error_kind": error_kind, "has_error": has_error_columns,
        "series_by": series_by, "evidence": evidence,
        "source": dataset["source"], "source_path": dataset["source_path"],
        "source_input_path": dataset["source_input_path"], "source_sha256": dataset["source_sha256"],
        "series": ordered_series,
        "points": [point for item in ordered_series for point in item["points"]],
        "point_count": point_count, "series_count": len(ordered_series),
    }


def resolve_charts(model: dict[str, Any], index_data: dict[str, Any] | None) -> dict[str, Any]:
    """Return JSON-serializable chart records plus common.issue diagnostics.

    Absence of both extension keys is a true no-op: all four collections empty.
    No CSV is opened unless a matching source-index record, declared SHA-256,
    actual file SHA-256, strict UTF-8 decoding, and .csv suffix all agree.
    """
    result: dict[str, Any] = {"charts": [], "datasets": [], "errors": [], "warnings": [], "completion_blockers": []}
    if not isinstance(model, dict):
        result["errors"].append(issue("chart_model_invalid", "Model must be an object"))
        return result
    if "datasets" not in model and "charts" not in model:
        return result
    errors = result["errors"]
    warnings = result["warnings"]
    blockers = result["completion_blockers"]
    datasets_list = model.get("datasets", [])
    charts_list = model.get("charts", [])
    if not isinstance(datasets_list, list):
        errors.append(issue("datasets_invalid", "datasets must be a list", "datasets"))
        datasets_list = []
    if not isinstance(charts_list, list):
        errors.append(issue("charts_invalid", "charts must be a list", "charts"))
        charts_list = []
    sources_list = model.get("sources") if isinstance(model.get("sources"), list) else []
    sources = {row.get("id"): row for row in sources_list if isinstance(row, dict) and isinstance(row.get("id"), str)}
    files: list[dict[str, Any]] | None = None
    if isinstance(index_data, dict):
        if isinstance(index_data.get("files"), list):
            files = index_data["files"]
        else:
            errors.append(issue("dataset_source_index_invalid", "source index requires a files list", "source_index"))
    elif index_data is not None:
        errors.append(issue("dataset_source_index_invalid", "source index must be an object", "source_index"))
    datasets: dict[str, dict[str, Any]] = {}
    for pos, raw_dataset in enumerate(datasets_list):
        resolved = _resolve_dataset(raw_dataset, pos, sources, files, errors)
        if resolved is None:
            continue
        if resolved["id"] in datasets:
            errors.append(issue("dataset_id_duplicate", resolved["id"], f"datasets[{pos}]"))
            continue
        datasets[resolved["id"]] = resolved
        result["datasets"].append(resolved)
    chart_ids: set[str] = set()
    for pos, raw_chart in enumerate(charts_list):
        resolved = _resolve_chart(raw_chart, pos, datasets, errors, warnings, blockers)
        if resolved is None:
            continue
        if resolved["id"] in chart_ids:
            errors.append(issue("chart_id_duplicate", resolved["id"], f"charts[{pos}]"))
            continue
        chart_ids.add(resolved["id"])
        result["charts"].append(resolved)
    # This check is intentional: Decimal and Path objects must not leak into
    # model_check reports, renderer integration, or verify_svg checkpoints.
    try:
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        errors.append(issue("chart_record_not_serializable", f"Resolved chart records are not strict JSON: {exc}"))
        result["charts"] = []
        result["datasets"] = []
    return result


__all__ = ["resolve_charts", "CHART_KINDS", "ERROR_KINDS"]
