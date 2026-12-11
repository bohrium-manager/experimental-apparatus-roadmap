#!/usr/bin/env python3
"""Check typed contract completeness and independently recompute final bindings."""
from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from common import default_fields, dump_json, issue, json_sha256, load_json, sha256_file, utc_now
from finalize_result import audit_chain, canonical_path, same_path
from output_contract import (
    declared_types,
    field_names,
    specs,
    status_code,
    unsupported_features,
    validate_value,
)

PATH_SUFFIXES = {".json", ".svg", ".png", ".pdf", ".csv", ".tsv", ".txt"}
BASE_FIELDS = ("case_id", "status", "sources", "uncertainty", "change_records", "null_reasons")


def walk_paths(value: Any, prefix: str = "result") -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            rows.extend(walk_paths(item, f"{prefix}.{key}"))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            rows.extend(walk_paths(item, f"{prefix}[{index}]"))
    elif isinstance(value, str) and value.startswith("/") and Path(value).suffix.lower() in PATH_SUFFIXES:
        rows.append((prefix, value))
    return rows


def _family(value: Any) -> str:
    word = status_code(value)
    if word in {"complete", "completed", "success", "succeeded", "done"}:
        return "complete"
    if word in {"partial", "failed", "failed_input"}:
        return "partial"
    if word in {"running", "pending"}:
        return "running"
    return "unknown"


def _items(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return value["items"]
    return []


def _has_null_reason(reasons: Any, field: str) -> bool:
    if isinstance(reasons, dict):
        value = reasons.get(field)
        return bool(value) or isinstance(value, dict) and bool(value)
    if isinstance(reasons, list):
        for row in reasons:
            if isinstance(row, dict):
                if field in row and bool(row[field]):
                    return True
                if row.get("field") == field and (row.get("reason") or row.get("message")):
                    return True
            elif isinstance(row, str) and field in row:
                return True
    if isinstance(reasons, str) and field in reasons:
        return True
    return False


def _unsupported(contract_specs: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for field, raw in contract_specs.items():
        found.extend(unsupported_features(raw, f"output_contract.{field}"))
        if isinstance(raw, dict) and "type" in raw and declared_types(raw) is None:
            found.append(f"output_contract.{field}.type: unsupported declaration")
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            found.append(f"output_contract.{field}.items: tuple/prefix-item schemas are unsupported")
    return list(dict.fromkeys(found))


def _add(errors: list[dict[str, Any]], code: str, message: str, path: str | None = None, **extra: Any) -> None:
    row = issue(code, message, path, **extra)
    if row not in errors:
        errors.append(row)


def _compare_shield(result: dict[str, Any], shield: dict[str, Any], status: str,
                    errors: list[dict[str, Any]], warnings: list[dict[str, Any]]) -> dict[str, Any] | None:
    for key in ("current_svg_path", "current_model_path", "source_index_path"):
        if canonical_path(shield.get(key)) is None:
            _add(errors, "finalization_current_path_missing", f"{key} must contain a resolvable current path", f"__finalization_checks.{key}")
    report_paths_raw = shield.get("report_paths")
    if not isinstance(report_paths_raw, dict):
        _add(errors, "finalization_report_paths_missing", "report_paths object is required", "__finalization_checks.report_paths")
        return None
    required_reports = {"model_check", "verification", "export", "visual_review"}
    if not required_reports.issubset(report_paths_raw):
        _add(errors, "finalization_report_paths_incomplete", "Current model-check, verification, export and visual-review reports are required")
    if any(canonical_path(report_paths_raw.get(role)) is None for role in required_reports):
        _add(errors, "finalization_report_path_invalid", "Required current report paths are not resolvable")
        return None
    if status == "complete" and shield.get("ok") is not True:
        _add(errors, "complete_with_failed_finalization_gate", "Complete status requires __finalization_checks.ok=true")
    if status == "complete" and shield.get("unresolved_original_fields"):
        _add(errors, "complete_with_unresolved_original_fields", "Finalization shield lists unproduced original fields",
             actual=shield.get("unresolved_original_fields"))
    if status != "complete" and shield.get("ok") is True:
        _add(errors, "partial_with_passed_finalization_gate", "A passing finalization gate disagrees with non-complete case status")
    verdict = shield.get("verdict") if isinstance(shield.get("verdict"), dict) else {}
    if _family(verdict.get("status")) != status:
        _add(errors, "finalization_verdict_status_mismatch", "Result case status and native finalization verdict differ",
             expected=status, actual=verdict.get("status"))
    if verdict.get("scientific_correctness") not in {None, "not_assessed"}:
        _add(errors, "scientific_claim_not_established", "Technical checks cannot establish a scientific-correctness claim")

    model_path = canonical_path(shield.get("current_model_path"))
    source_index_path = canonical_path(shield.get("source_index_path"))
    svg_path = canonical_path(shield.get("current_svg_path"))
    if not all((model_path, source_index_path, svg_path)):
        return None
    edit_path = canonical_path(report_paths_raw.get("edit")) if report_paths_raw.get("edit") is not None else None
    try:
        fresh = audit_chain(
            model_path, source_index_path, svg_path,
            canonical_path(report_paths_raw["model_check"]),
            canonical_path(report_paths_raw["verification"]),
            canonical_path(report_paths_raw["export"]),
            canonical_path(report_paths_raw["visual_review"]), edit_path,
        )
    except Exception as exc:
        # Malformed shield paths/types are contract errors, not permission to skip the audit.
        _add(errors, "finalization_recheck_failed", f"{type(exc).__name__}: {exc}")
        return None
    for row in fresh["errors"]:
        _add(errors, str(row.get("code", "finalization_chain_error")), str(row.get("message", row)),
             row.get("path") if isinstance(row.get("path"), str) else None, recheck=row)
    for row in fresh["warnings"]:
        warning = issue("current_chain_warning", str(row))
        if warning not in warnings:
            warnings.append(warning)

    expected_scalars = {
        "current_svg_sha256": fresh["current_svg_sha256"],
        "current_model_sha256": fresh["current_model_sha256"],
        "current_model_file_sha256": fresh["current_model_file_sha256"],
        "source_index_sha256": fresh["source_index_sha256"],
    }
    for key, actual in expected_scalars.items():
        if not isinstance(actual, str) or shield.get(key) != actual:
            _add(errors, f"{key}_mismatch", "Recorded root hash differs from freshly recomputed current bytes/model",
                 f"__finalization_checks.{key}", expected=actual, actual=shield.get(key))
    for key, fresh_value in (("report_file_sha256", fresh["report_file_sha256"]),
                             ("artifact_file_sha256", fresh["artifact_file_sha256"])):
        recorded = shield.get(key)
        if not isinstance(recorded, dict):
            _add(errors, f"{key}_missing", f"{key} must be an object", f"__finalization_checks.{key}")
            continue
        if set(recorded) != set(fresh_value):
            _add(errors, f"{key}_coverage_mismatch", "Recorded and current hash-binding path sets differ",
                 expected=sorted(fresh_value), actual=sorted(recorded))
        for name, actual in fresh_value.items():
            if not isinstance(actual, str) or recorded.get(name) != actual:
                _add(errors, f"{key}_mismatch", f"Fresh SHA-256 differs for {name}",
                     f"__finalization_checks.{key}.{name}", expected=actual, actual=recorded.get(name))
    if shield.get("report_paths") != fresh["report_paths"]:
        _add(errors, "finalization_report_path_binding_mismatch", "Resolved current report paths differ from finalization record")
    visual = shield.get("visual_review") if isinstance(shield.get("visual_review"), dict) else {}
    if visual.get("observations_created_by_finalizer") is not False:
        _add(errors, "visual_observation_provenance_missing", "Shield must explicitly state that finalizer created no observations")
    reported_review = fresh["reports"].get("visual_review") if isinstance(fresh["reports"].get("visual_review"), dict) else {}
    if visual.get("input_observation_file_sha256") != reported_review.get("input_observation_file_sha256"):
        _add(errors, "visual_observation_hash_binding_mismatch", "Shield and current validation bind different raw observations")
    if visual.get("validated_artifacts") != fresh["validated_review_artifacts"]:
        _add(errors, "visual_validated_artifacts_binding_mismatch", "Shield and current validated artifact coverage differ")
    return fresh


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--out")
    args = parser.parse_args()
    case_path = Path(args.case).resolve()
    result_path = Path(args.result).resolve()
    report_path = Path(args.out).resolve() if args.out else result_path.parent / "result_check.json"
    case = load_json(case_path)
    result = load_json(result_path)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if not isinstance(case, dict):
        raise ValueError("case.json must contain a JSON object")
    if not isinstance(result, dict):
        raise ValueError("result.json must contain an object")

    # check_result writes only its own report, never the case, result, evidence or a linked artifact.
    protected = {case_path, result_path}
    for _, raw in walk_paths(result):
        path = canonical_path(raw)
        if path is not None:
            protected.add(path)
    if report_path.is_relative_to(Path("/input")) or report_path in protected:
        raise ValueError(f"Refusing to overwrite an input/result/linked artifact with --out: {report_path}")

    expected_id = case.get("case_id", case.get("id"))
    if result.get("case_id") != expected_id:
        _add(errors, "case_id_mismatch", f"Expected {expected_id!r}, got {result.get('case_id')!r}", "case_id")
    contract_specs = specs(case.get("output_contract"))
    fields = field_names(case.get("output_contract"))
    effective_fields = fields or [field for field in default_fields() if field in result]
    for field in effective_fields:
        if field not in result:
            _add(errors, "contract_field_missing", field, field)
    for feature in _unsupported(contract_specs):
        _add(errors, "output_contract_unsupported", f"Unsupported contract feature blocks validation: {feature}", feature)

    status_value_actual = result.get("status")
    status = _family(status_value_actual)
    if status == "unknown":
        _add(errors, "status_invalid", f"Unrecognized or empty case status vocabulary: {status_value_actual!r}", "status")
    for field in fields + [field for field in BASE_FIELDS if field not in fields and field in contract_specs]:
        if field in result:
            validate_value(result.get(field), contract_specs.get(field), field, errors)
    for field in ("sources", "uncertainty", "change_records"):
        if field not in result:
            _add(errors, "required_list_missing", field, field)
        elif field not in contract_specs and not isinstance(result.get(field), list):
            _add(errors, "required_list_missing", field, field)
    null_reasons = result.get("null_reasons")
    if "null_reasons" not in contract_specs and not isinstance(null_reasons, dict):
        _add(errors, "null_reasons_missing", "An object explaining unproduced fields is required", "null_reasons")
    for field in fields:
        if field in result and result[field] is None and not _has_null_reason(null_reasons, field):
            _add(errors, "null_reason_missing", field, field)
        if status == "complete" and field in result and result[field] is None:
            _add(errors, "complete_with_null", field, field)
    if status == "complete":
        for field in fields:
            if field in {"case_id", "status", "uncertainty", "change_records", "null_reasons", "exceptions"}:
                continue
            value = result.get(field)
            if value is False or value == "" or value == [] or value == {}:
                _add(errors, "complete_with_typed_empty_field", "Complete status cannot use a typed empty/unproduced original value", field)
        if not _items(result.get("sources")):
            _add(errors, "complete_without_sources", "Complete result must identify actual sources", "sources")
        if not _items(result.get("change_records")):
            _add(errors, "complete_without_change_records", "Complete result must contain actual generation/edit records", "change_records")

    # Re-check the existing input-case provenance when present; fields are not assumed to exist.
    provenance = result.get("__workflow_provenance") if isinstance(result.get("__workflow_provenance"), dict) else {}
    if provenance.get("source_case") is not None and not same_path(provenance.get("source_case"), case_path):
        _add(errors, "workflow_case_path_mismatch", "Result belongs to another input case path")
    if provenance.get("source_case_sha256") is not None:
        try:
            actual_case_hash = sha256_file(case_path)
            if provenance.get("source_case_sha256") != actual_case_hash:
                _add(errors, "workflow_case_hash_mismatch", "Input case bytes changed after initialization")
        except OSError as exc:
            _add(errors, "case_unreadable", f"{type(exc).__name__}: {exc}", str(case_path))

    shield = result.get("__finalization_checks")
    fresh: dict[str, Any] | None = None
    if shield is not None:
        if not isinstance(shield, dict):
            _add(errors, "finalization_checks_invalid", "__finalization_checks must be an object")
        else:
            fresh = _compare_shield(result, shield, status, errors, warnings)
    elif status == "complete":
        _add(errors, "finalization_checks_missing", "Complete result needs a current hash-bound finalization shield")

    paths = walk_paths(result)
    for pointer, raw in paths:
        path = Path(raw)
        if not path.is_file():
            _add(errors, "artifact_missing", raw, pointer)
            continue
        suffix = path.suffix.lower()
        try:
            if suffix == ".png" and not path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
                _add(errors, "png_signature_invalid", raw, pointer)
            elif suffix == ".pdf" and not path.read_bytes().startswith(b"%PDF-"):
                _add(errors, "pdf_signature_invalid", raw, pointer)
            elif suffix == ".svg":
                root = ET.parse(path).getroot()
                if root.tag != "{http://www.w3.org/2000/svg}svg":
                    _add(errors, "svg_root_invalid", raw, pointer)
                if fresh is not None and path.resolve() == Path(fresh["svg_path"]).resolve():
                    if root.get("data-model-sha256") != json_sha256(fresh["model"]):
                        _add(errors, "svg_model_hash_mismatch", "Fresh current SVG does not bind current canonical model", pointer)
            elif suffix == ".json":
                data = load_json(path)
                if isinstance(data, dict) and data.get("schema_version", "").startswith("evidence-schematic-") and "ok" in data and data.get("ok") is False:
                    _add(errors, "linked_verification_failed", f"{raw} reports ok=false", pointer)
        except Exception as exc:
            _add(errors, "artifact_unreadable", f"{raw}: {type(exc).__name__}: {exc}", pointer)

    if status == "complete" and fresh is not None:
        artifacts = {row.get("format"): row for row in fresh["current_artifacts"]}
        if set(artifacts) != {"png", "pdf"}:
            _add(errors, "complete_artifact_coverage_missing", "Complete result requires current PNG and PDF bindings")
        if not Path(fresh["svg_path"]).is_file():
            _add(errors, "editable_svg_missing", "Complete result needs its current editable SVG")

    report = {
        "schema_version": "evidence-schematic-result-check/v1", "checked_at_utc": utc_now(),
        "case": str(case_path), "result": str(result_path),
        "ok": not errors, "status": status, "status_value": status_value_actual,
        "original_contract_fields": fields,
        "checked_paths": list(dict.fromkeys(raw for _, raw in paths)),
        "fresh_current_hashes": {
            key: fresh.get(key) for key in ("current_svg_sha256", "current_model_sha256",
                                            "current_model_file_sha256", "source_index_sha256",
                                            "report_file_sha256", "artifact_file_sha256")
        } if fresh is not None else None,
        "scientific_correctness": "not_assessed",
        "summary": {"errors": len(errors), "warnings": len(warnings)},
        "errors": errors, "warnings": warnings,
    }
    dump_json(report_path, report)
    print(json.dumps({"ok": report["ok"], "status": status, "summary": report["summary"],
                      "errors": errors, "warnings": warnings, "report": str(report_path)},
                     ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
