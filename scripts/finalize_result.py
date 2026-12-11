#!/usr/bin/env python3
"""Finalize a typed result only from current, hash-bound technical evidence.

The visual-review argument is a validation produced by review_figure.py from an
Agent-authored observation.  This program never creates or upgrades observations
and never decides scientific correctness.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from common import (
    collect_output_fields,
    default_fields,
    dump_json,
    issue,
    json_sha256,
    load_json,
    sha256_file,
    utc_now,
)
from output_contract import (
    coerce,
    empty_value,
    enum_values,
    field_names,
    specs,
    status_code,
    status_value,
    unsupported_features,
    validate_value,
)

HASH_RE = re.compile(r"^[0-9a-f]{64}$")
MODEL_CHECK_SCHEMA = "experimental-apparatus-model-check/v1"
VERIFY_SCHEMA = "experimental-apparatus-svg-verification/v1"
EXPORT_SCHEMA = "experimental-apparatus-export/v1"
EDIT_SCHEMA = "experimental-apparatus-edit/v2"
REVIEW_SCHEMA = "experimental-apparatus-visual-review-validation/v1"
CONTENT_KEYS = ("entities", "relations", "regions", "groups", "localizations", "datasets", "charts")
ALIASES = (
    "editable_source", "exported_artifacts", "export_artifact", "rendered_preview",
    "content_map", "entity_relation_table", "verification_report", "compliance_checks", "exceptions",
)
BASE_FIELDS = ("case_id", "status", "sources", "uncertainty", "change_records", "null_reasons")


def resolved(path: str | Path) -> str:
    return str(Path(path).resolve())


def canonical_path(raw: Any) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return Path(raw).resolve()
    except (OSError, RuntimeError):
        return None


def same_path(raw: Any, expected: Path) -> bool:
    actual = canonical_path(raw)
    return actual is not None and actual == expected


def _dedupe(rows: list[Any]) -> list[Any]:
    answer: list[Any] = []
    seen: set[str] = set()
    for row in rows:
        try:
            key = json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False)
        except (TypeError, ValueError):
            key = repr(row)
        if key not in seen:
            seen.add(key)
            answer.append(row)
    return answer


def _native_items(value: Any) -> list[Any]:
    if isinstance(value, list):
        return copy.deepcopy(value)
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return copy.deepcopy(value["items"])
    return []


def _substantive(value: Any) -> bool:
    """Typed empty values remain unproduced; zero is a real supplied number."""
    return not (value is None or value is False or value == "" or value == [] or value == {})


def _status_family(value: Any) -> str:
    word = status_code(value)
    if word in {"complete", "completed", "success", "succeeded", "done"}:
        return "complete"
    if word in {"partial", "failed", "failed_input"}:
        return "partial"
    if word in {"running", "pending"}:
        return "running"
    return "unknown"


def _load(path: Path, role: str, errors: list[dict[str, Any]]) -> Any:
    try:
        return load_json(path)
    except Exception as exc:
        errors.append(issue(
            f"{role}_unreadable", f"{type(exc).__name__}: {exc}", str(path),
        ))
        return None


def _actual_hash(path: Path, role: str, errors: list[dict[str, Any]]) -> str | None:
    if not path.is_file():
        errors.append(issue(f"{role}_missing", f"Required current file does not exist: {path}", str(path)))
        return None
    try:
        return sha256_file(path)
    except OSError as exc:
        errors.append(issue(f"{role}_unreadable", f"{type(exc).__name__}: {exc}", str(path)))
        return None


def _require_array(report: Any, key: str, role: str, errors: list[dict[str, Any]]) -> list[Any]:
    value = report.get(key, []) if isinstance(report, dict) else []
    if not isinstance(value, list):
        errors.append(issue(f"{role}_{key}_invalid", f"{role}.{key} must be an array"))
        return []
    return value


def _binding_path(report: dict[str, Any], key: str, expected: Path, role: str,
                   errors: list[dict[str, Any]]) -> None:
    # Check only fields the producer actually declared; never invent report data.
    if key in report and not same_path(report.get(key), expected):
        errors.append(issue(
            f"{role}_{key}_path_mismatch", f"Expected {expected}, got {report.get(key)!r}",
        ))


def audit_chain(model_path: Path, source_index_path: Path, svg_path: Path,
                model_check_path: Path, verification_path: Path, export_path: Path,
                visual_review_path: Path, edit_report_path: Path | None = None) -> dict[str, Any]:
    """Independently re-read and hash every current input, report and artifact."""
    model_path, source_index_path, svg_path = model_path.resolve(), source_index_path.resolve(), svg_path.resolve()
    report_paths = {
        "model_check": model_check_path.resolve(),
        "verification": verification_path.resolve(),
        "export": export_path.resolve(),
        "visual_review": visual_review_path.resolve(),
    }
    if edit_report_path is not None:
        report_paths["edit"] = edit_report_path.resolve()
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    current_model_file_sha256 = _actual_hash(model_path, "current_model", errors)
    source_index_sha256 = _actual_hash(source_index_path, "source_index", errors)
    current_svg_sha256 = _actual_hash(svg_path, "current_svg", errors)
    model = _load(model_path, "current_model", errors) if current_model_file_sha256 else None
    index = _load(source_index_path, "source_index", errors) if source_index_sha256 else None
    current_model_sha256: str | None = None
    if isinstance(model, dict):
        try:
            current_model_sha256 = json_sha256(model)
        except (TypeError, ValueError) as exc:
            errors.append(issue("current_model_canonicalization_failed", str(exc), str(model_path)))
    else:
        errors.append(issue("current_model_not_object", "Current model must be a JSON object", str(model_path)))
    if not isinstance(index, dict):
        errors.append(issue("source_index_not_object", "Source index must be a JSON object", str(source_index_path)))
    elif not isinstance(index.get("files"), list):
        errors.append(issue("source_index_files_invalid", "Source index files must be an array", str(source_index_path)))

    svg_model_sha256: str | None = None
    if current_svg_sha256:
        try:
            root = ET.parse(svg_path).getroot()
            if root.tag != "{http://www.w3.org/2000/svg}svg":
                errors.append(issue("current_svg_root_invalid", "Current editable root is not SVG", str(svg_path)))
            svg_model_sha256 = root.get("data-model-sha256")
            if current_model_sha256 is not None and svg_model_sha256 != current_model_sha256:
                errors.append(issue(
                    "current_svg_model_hash_mismatch", "SVG data-model-sha256 differs from the current canonical model",
                    expected=current_model_sha256, actual=svg_model_sha256,
                ))
        except Exception as exc:
            errors.append(issue("current_svg_unreadable", f"{type(exc).__name__}: {exc}", str(svg_path)))

    reports: dict[str, Any] = {}
    report_file_sha256: dict[str, Any] = {}
    for role, path in report_paths.items():
        digest = _actual_hash(path, f"{role}_report", errors)
        report_file_sha256[role] = digest
        reports[role] = _load(path, f"{role}_report", errors) if digest else None

    model_check = reports["model_check"]
    if not isinstance(model_check, dict):
        errors.append(issue("model_check_not_object", "Model-check report must be an object"))
        model_check = {}
    if model_check.get("schema_version") != MODEL_CHECK_SCHEMA:
        errors.append(issue("model_check_schema_mismatch", f"Expected {MODEL_CHECK_SCHEMA}"))
    if model_check.get("ok") is not True:
        errors.append(issue("model_check_not_ok", "Current model-check does not report ok=true"))
    check_errors = _require_array(model_check, "errors", "model_check", errors)
    blockers = _require_array(model_check, "completion_blockers", "model_check", errors)
    _require_array(model_check, "warnings", "model_check", errors)
    if check_errors:
        errors.append(issue("model_check_errors_present", "Model-check errors block completion", actual=check_errors))
    if blockers:
        errors.append(issue("model_check_completion_blockers", "Model-check completion_blockers block completion", actual=blockers))
    _binding_path(model_check, "model", model_path, "model_check", errors)
    _binding_path(model_check, "source_index", source_index_path, "model_check", errors)
    for key, actual in (("input_model_file_sha256", current_model_file_sha256),
                        ("canonical_model_sha256", current_model_sha256),
                        ("source_index_file_sha256", source_index_sha256)):
        if key in model_check and model_check.get(key) != actual:
            errors.append(issue(f"model_check_{key}_mismatch", "Declared model-check hash is stale"))

    verification = reports["verification"]
    if not isinstance(verification, dict):
        errors.append(issue("verification_not_object", "SVG verification report must be an object"))
        verification = {}
    if verification.get("schema_version") != VERIFY_SCHEMA:
        errors.append(issue("verification_schema_mismatch", f"Expected {VERIFY_SCHEMA}"))
    if verification.get("ok") is not True:
        errors.append(issue("verification_not_ok", "Current SVG verification does not report ok=true"))
    verification_errors = _require_array(verification, "errors", "verification", errors)
    _require_array(verification, "warnings", "verification", errors)
    if verification_errors:
        errors.append(issue("verification_errors_present", "SVG verification errors block completion", actual=verification_errors))
    for key, expected_path in (("model", model_path), ("source_index", source_index_path), ("svg", svg_path)):
        if not same_path(verification.get(key), expected_path):
            errors.append(issue(f"verification_{key}_path_mismatch", f"Verification must bind current {key}: {expected_path}"))
    for key, actual in (("input_model_file_sha256", current_model_file_sha256),
                        ("canonical_model_sha256", current_model_sha256),
                        ("source_index_file_sha256", source_index_sha256),
                        ("input_svg_file_sha256", current_svg_sha256)):
        if not isinstance(actual, str) or verification.get(key) != actual:
            errors.append(issue(f"verification_{key}_mismatch", "Verification hash differs from the current file",
                                expected=actual, actual=verification.get(key)))

    export = reports["export"]
    if not isinstance(export, dict):
        errors.append(issue("export_not_object", "Export report must be an object"))
        export = {}
    if export.get("schema_version") != EXPORT_SCHEMA:
        errors.append(issue("export_schema_mismatch", f"Expected {EXPORT_SCHEMA}"))
    if export.get("ok") is not True:
        errors.append(issue("export_not_ok", "Current export does not report ok=true"))
    _require_array(export, "warnings", "export", errors)
    if "errors" in export:
        export_errors = _require_array(export, "errors", "export", errors)
        if export_errors:
            errors.append(issue("export_errors_present", "Export errors block completion", actual=export_errors))
    if not same_path(export.get("input_svg"), svg_path):
        errors.append(issue("export_svg_path_mismatch", "Export input_svg must be the current editable SVG"))
    for key in ("input_svg_sha256", "current_svg_sha256"):
        if not isinstance(current_svg_sha256, str) or export.get(key) != current_svg_sha256:
            errors.append(issue(f"export_{key}_mismatch", "Export SVG byte hash differs from current SVG",
                                expected=current_svg_sha256, actual=export.get(key)))
    requested = export.get("requested") if isinstance(export.get("requested"), dict) else {}
    if requested.get("png_300dpi") is not True or requested.get("pdf") is not True:
        errors.append(issue("export_request_incomplete", "Both actual 300-dpi PNG and PDF must be requested"))

    export_rows = export.get("artifacts") if isinstance(export.get("artifacts"), list) else []
    by_format: dict[str, dict[str, Any]] = {}
    malformed_artifacts = False
    for row in export_rows:
        if not isinstance(row, dict) or row.get("format") not in {"png", "pdf"} or row.get("format") in by_format:
            malformed_artifacts = True
        else:
            by_format[row["format"]] = row
    if malformed_artifacts or len(export_rows) != 2 or set(by_format) != {"png", "pdf"}:
        errors.append(issue("export_artifact_set_mismatch", "Export must contain exactly one PNG and one PDF artifact"))
    artifact_file_sha256: dict[str, Any] = {}
    current_artifacts: list[dict[str, Any]] = []
    for fmt in ("png", "pdf"):
        row = by_format.get(fmt)
        if row is None:
            continue
        path = canonical_path(row.get("path"))
        if path is None:
            errors.append(issue(f"export_{fmt}_path_missing", "Export artifact needs an actual path"))
            continue
        actual_hash = _actual_hash(path, f"export_{fmt}_artifact", errors)
        artifact_file_sha256[str(path)] = actual_hash
        current_artifacts.append({"path": str(path), "format": fmt, "sha256": actual_hash})
        if row.get("exists") is not True or row.get("compliant") is not True:
            errors.append(issue(f"export_{fmt}_not_compliant", "Artifact must have exists=true and compliant=true", str(path)))
        if not isinstance(actual_hash, str) or not HASH_RE.fullmatch(str(row.get("sha256", ""))) or row.get("sha256") != actual_hash:
            errors.append(issue(f"export_{fmt}_hash_mismatch", "Artifact byte hash differs from export report",
                                expected=actual_hash, actual=row.get("sha256")))
        if row.get("source_svg_sha256") != current_svg_sha256:
            errors.append(issue(f"export_{fmt}_source_svg_mismatch", "Artifact is not bound to current SVG",
                                expected=current_svg_sha256, actual=row.get("source_svg_sha256")))

    companions = export.get("editable_sources_and_companions")
    if not isinstance(companions, list):
        errors.append(issue("export_companions_missing", "Export must bind editable sources and verification companions"))
        companions = []
    expected_companions = {
        "svg": (None, svg_path, current_svg_sha256, "source_path", "source_sha256"),
        "model": ("model", model_path, current_model_file_sha256, "source_path", "source_sha256"),
        "source_index": ("source_index", source_index_path, source_index_sha256, "source_path", "source_sha256"),
        "verification": ("verification", verification_path, report_file_sha256.get("verification"), "source_path", "source_sha256"),
    }
    for role, (argument, source_path, source_hash, path_key, hash_key) in expected_companions.items():
        candidates = [row for row in companions if isinstance(row, dict) and
                      ((row.get("format") == "svg") if role == "svg" else (row.get("argument") == argument))]
        if len(candidates) != 1:
            errors.append(issue(f"export_companion_{role}_missing", "Expected exactly one current companion binding"))
            continue
        row = candidates[0]
        if not same_path(row.get(path_key), source_path) or row.get(hash_key) != source_hash:
            errors.append(issue(f"export_companion_{role}_source_mismatch", "Companion source path/hash is not current"))
        copied_path = canonical_path(row.get("path"))
        copied_hash = _actual_hash(copied_path, f"export_companion_{role}", errors) if copied_path else None
        if (copied_path is None or row.get("exists") is not True or row.get("copied_sha256_matches") is not True
                or row.get("sha256") != copied_hash or copied_hash != source_hash):
            errors.append(issue(f"export_companion_{role}_copy_mismatch", "Companion copy does not match its current source"))
        if role == "model" and (row.get("canonical_model_sha256") != current_model_sha256
                                or row.get("svg_model_sha256") != current_model_sha256):
            errors.append(issue("export_companion_model_semantic_mismatch", "Export companion does not bind canonical model to SVG"))
        if role == "source_index" and row.get("source_index_file_sha256") != source_index_sha256:
            errors.append(issue("export_companion_source_index_hash_mismatch", "Companion source-index hash is stale"))
        if role == "verification" and row.get("verification_ok") is not True:
            errors.append(issue("export_companion_verification_not_ok", "Export companion verification_ok must be true"))

    review = reports["visual_review"]
    if not isinstance(review, dict):
        errors.append(issue("visual_review_not_object", "Visual-review validation must be an object"))
        review = {}
    if review.get("schema_version") != REVIEW_SCHEMA:
        errors.append(issue("visual_review_schema_mismatch", f"Expected {REVIEW_SCHEMA}"))
    if review.get("ok") is not True:
        errors.append(issue("visual_review_not_ok", "No compliant current Agent-authored visual observation was validated"))
    review_issues = _require_array(review, "issues", "visual_review", errors)
    if review_issues:
        errors.append(issue("visual_review_issues_present", "Visual-review validation issues block completion", actual=review_issues))
    if review.get("current_svg_sha256") != current_svg_sha256:
        errors.append(issue("visual_review_svg_hash_mismatch", "Visual review is not bound to current SVG"))
    observation_hash = review.get("input_observation_file_sha256")
    if not isinstance(observation_hash, str) or not HASH_RE.fullmatch(observation_hash):
        errors.append(issue("visual_review_observation_hash_invalid", "Validated review must bind the raw observation file SHA-256"))
    validated = _require_array(review, "validated_artifacts", "visual_review", errors)
    validated_by_format: dict[str, dict[str, Any]] = {}
    for row in validated:
        if not isinstance(row, dict) or row.get("format") not in {"png", "pdf"} or row.get("format") in validated_by_format:
            errors.append(issue("visual_review_artifact_invalid", "Validated artifacts must be unique PNG/PDF objects"))
            continue
        validated_by_format[row["format"]] = row
    if len(validated) != 2 or set(validated_by_format) != {"png", "pdf"}:
        errors.append(issue("visual_review_artifact_coverage", "Validation must cover both current PNG and PDF"))
    for fmt, export_row in by_format.items():
        row = validated_by_format.get(fmt)
        if row is None:
            continue
        expected_path = canonical_path(export_row.get("path"))
        actual_hash = artifact_file_sha256.get(str(expected_path)) if expected_path else None
        if not same_path(row.get("path"), expected_path) if expected_path else True:
            errors.append(issue(f"visual_review_{fmt}_path_mismatch", "Validation does not bind current artifact path"))
        if row.get("sha256") != actual_hash or export_row.get("sha256") != actual_hash:
            errors.append(issue(f"visual_review_{fmt}_hash_mismatch", "Validation does not bind current artifact SHA-256"))
        if row.get("observed") is not True:
            errors.append(issue(f"visual_review_{fmt}_not_observed", "Only an actual Agent observation may set observed=true"))
        observations = row.get("observations")
        if not isinstance(observations, list) or not observations or any(not isinstance(text, str) or not text.strip() for text in observations):
            errors.append(issue(f"visual_review_{fmt}_observations_empty", "Validated observations must be non-empty and Agent-authored"))
        if not isinstance(row.get("issues"), list):
            errors.append(issue(f"visual_review_{fmt}_issues_invalid", "Validated artifact issues must be an array"))
        elif row["issues"]:
            errors.append(issue(f"visual_review_{fmt}_unresolved_issues", "Every unresolved issue on the observed artifact blocks completion", actual=copy.deepcopy(row["issues"])))

    edit_preservation: dict[str, Any] | None = None
    if edit_report_path is not None:
        edit = reports.get("edit")
        if not isinstance(edit, dict):
            errors.append(issue("edit_not_object", "Edit report must be an object"))
            edit = {}
        if edit.get("schema_version") != EDIT_SCHEMA:
            errors.append(issue("edit_schema_mismatch", f"Expected {EDIT_SCHEMA}"))
        if edit.get("ok") is not True:
            errors.append(issue("edit_not_ok", "Supplied edit report does not report ok=true"))
        edit_errors = _require_array(edit, "errors", "edit", errors)
        if edit_errors:
            errors.append(issue("edit_errors_present", "Edit errors block completion", actual=edit_errors))
        preserved = edit.get("preserved") if isinstance(edit.get("preserved"), dict) else {}
        if preserved.get("ok") is not True:
            errors.append(issue("edit_preservation_failed", "EditChange requires preserved.ok=true"))
        edit_preservation = {
            "ok": preserved.get("ok") is True,
            "elements": copy.deepcopy(preserved.get("elements", [])),
            "expected_scoped_updates": copy.deepcopy(preserved.get("expected_scoped_updates", [])),
            "scope": "Only explicitly untouched protected/semantic elements are controlled; expected global or scoped changes may differ.",
            "all_elements_unchanged": False,
        }
        for key, expected_path in (("output_svg", svg_path), ("output_model", model_path)):
            if not same_path(edit.get(key), expected_path):
                errors.append(issue(f"edit_{key}_path_mismatch", f"Edit output must be the current {key}"))
        if edit.get("output_svg_sha256") != current_svg_sha256:
            errors.append(issue("edit_output_svg_hash_mismatch", "Edit output_svg_sha256 must match current SVG"))
        input_svg = canonical_path(edit.get("input_svg"))
        input_model = canonical_path(edit.get("input_model"))
        actual_input_svg_hash = _actual_hash(input_svg, "edit_input_svg", errors) if input_svg else None
        actual_input_model_hash = _actual_hash(input_model, "edit_input_model", errors) if input_model else None
        if input_svg is None or edit.get("input_svg_sha256") != actual_input_svg_hash:
            errors.append(issue("edit_input_svg_binding_mismatch", "Edit input SVG path/hash cannot be verified"))
        if input_model is None or edit.get("input_model_sha256") != actual_input_model_hash:
            errors.append(issue("edit_input_model_binding_mismatch", "Edit input_model_sha256 must be the actual input model byte SHA-256"))
        before_model = _load(input_model, "edit_input_model", errors) if input_model and actual_input_model_hash else None
        if before_model is not None:
            try:
                before_hash = json_sha256(before_model)
                if edit.get("model_before_sha256_semantic") != before_hash:
                    errors.append(issue("edit_model_before_semantic_mismatch", "model_before_sha256_semantic differs from actual input model"))
            except (TypeError, ValueError) as exc:
                errors.append(issue("edit_input_model_canonicalization_failed", str(exc)))

    for role, report in reports.items():
        if isinstance(report, dict):
            for warning in _native_items(report.get("warnings")):
                warnings.append({"stage": role, "warning": warning})
    return {
        "ok": not errors,
        "errors": _dedupe(errors), "warnings": _dedupe(warnings),
        "model": model, "source_index_data": index,
        "model_path": str(model_path), "source_index_path": str(source_index_path), "svg_path": str(svg_path),
        "current_model_sha256": current_model_sha256,
        "current_model_file_sha256": current_model_file_sha256,
        "source_index_sha256": source_index_sha256,
        "current_svg_sha256": current_svg_sha256,
        "svg_model_sha256": svg_model_sha256,
        "report_paths": {key: str(path) for key, path in report_paths.items()},
        "report_file_sha256": report_file_sha256,
        "reports": reports,
        "artifact_file_sha256": artifact_file_sha256,
        "current_artifacts": current_artifacts,
        "export_artifacts": copy.deepcopy(export_rows),
        "edit_preservation": edit_preservation,
        "validated_review_artifacts": copy.deepcopy(validated),
    }


def _unsupported_contract(contract_specs: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for field, raw in contract_specs.items():
        found.extend(unsupported_features(raw, f"output_contract.{field}"))
        if isinstance(raw, dict) and "type" in raw:
            from output_contract import declared_types
            if declared_types(raw) is None:
                found.append(f"output_contract.{field}.type: unsupported declaration")
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            found.append(f"output_contract.{field}.items: tuple/prefix-item schemas are unsupported")
    return list(dict.fromkeys(found))


def _protected_result_path(result_path: Path, inputs: list[Path]) -> None:
    if result_path.is_relative_to(Path("/input")):
        raise ValueError("Refusing to write result.json into the read-only /input tree")
    for path in inputs:
        if result_path == path.resolve():
            raise ValueError(f"Refusing to overwrite an input/report with --result: {result_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--source-index", required=True)
    parser.add_argument("--model-check", required=True)
    parser.add_argument("--verification", required=True)
    parser.add_argument("--export-report", required=True)
    parser.add_argument("--editable-svg", required=True)
    parser.add_argument("--edit-report")
    parser.add_argument("--visual-review", required=True, help="review_figure.py validation; raw observations are not accepted")
    args = parser.parse_args()

    case_path = Path(args.case).resolve()
    result_path = Path(args.result).resolve()
    model_path, index_path, svg_path = Path(args.model).resolve(), Path(args.source_index).resolve(), Path(args.editable_svg).resolve()
    model_check_path, verification_path = Path(args.model_check).resolve(), Path(args.verification).resolve()
    export_path, review_path = Path(args.export_report).resolve(), Path(args.visual_review).resolve()
    edit_path = Path(args.edit_report).resolve() if args.edit_report else None
    supplied_inputs = [case_path, model_path, index_path, svg_path, model_check_path, verification_path, export_path, review_path]
    if edit_path:
        supplied_inputs.append(edit_path)
    _protected_result_path(result_path, supplied_inputs)

    case = load_json(case_path)
    result = load_json(result_path)
    if not isinstance(case, dict):
        raise ValueError("case.json must contain a JSON object")
    if not isinstance(result, dict):
        raise ValueError("Initialize result.json as an object before finalization")
    contract = case.get("output_contract")
    contract_specs = specs(contract)
    original_fields = field_names(contract)
    effective_fields = original_fields or [field for field in default_fields() if field in result]
    for field in BASE_FIELDS:
        if field not in effective_fields:
            effective_fields.append(field)
    expected_id = case.get("case_id", case.get("id"))

    audit = audit_chain(model_path, index_path, svg_path, model_check_path, verification_path,
                        export_path, review_path, edit_path)
    errors = list(audit["errors"])
    model = audit["model"] if isinstance(audit["model"], dict) else {}
    index = audit["source_index_data"] if isinstance(audit["source_index_data"], dict) else {}
    if result.get("case_id") != expected_id or model.get("case_id") != expected_id:
        errors.append(issue("case_id_mismatch", "Case, result and model case_id values must be exactly equal",
                            expected=expected_id, result=result.get("case_id"), model=model.get("case_id")))
    provenance = result.get("__workflow_provenance") if isinstance(result.get("__workflow_provenance"), dict) else {}
    if provenance.get("source_case") is not None and not same_path(provenance.get("source_case"), case_path):
        errors.append(issue("workflow_case_path_mismatch", "Result was initialized for another case path"))
    if provenance.get("source_case_sha256") is not None:
        actual_case_hash = _actual_hash(case_path, "case", errors)
        if provenance.get("source_case_sha256") != actual_case_hash:
            errors.append(issue("workflow_case_hash_mismatch", "Input case changed after result initialization"))
    unsupported = _unsupported_contract(contract_specs)
    for feature in unsupported:
        errors.append(issue("output_contract_unsupported", f"Unsupported contract feature blocks completion: {feature}", feature))

    # Original fields are retained; only genuinely absent contract fields receive a typed empty value.
    for field in original_fields:
        if field not in result and field not in BASE_FIELDS:
            result[field] = coerce(empty_value(contract_specs.get(field)), contract_specs.get(field), field)
            errors.append(issue("contract_field_was_missing", "Restored an original field only as a typed unproduced value", field))
    effective_set = set(effective_fields)
    changed: list[str] = []
    reasons: dict[str, Any] = {}
    existing_reasons = result.get("null_reasons")
    if isinstance(existing_reasons, dict):
        reasons = copy.deepcopy(existing_reasons)
    elif isinstance(existing_reasons, list):
        for row in existing_reasons:
            if isinstance(row, dict):
                reasons.update(copy.deepcopy(row))

    def put(field: str, value: Any) -> None:
        if field not in effective_set:
            return
        raw = contract_specs.get(field)
        result[field] = coerce(copy.deepcopy(value), raw, field)
        changed.append(field)
        reasons.pop(field, None)

    index_files = index.get("files") if isinstance(index.get("files"), list) else []
    sources = copy.deepcopy(index_files)
    versions = {row.get("path"): row.get("version") for row in model.get("sources", []) if isinstance(row, dict)}
    for source in sources:
        if isinstance(source, dict):
            source["version"] = versions.get(source.get("path"))
    model_uncertainty = copy.deepcopy(model.get("uncertainty", [])) if isinstance(model.get("uncertainty", []), list) else []
    preserved_uncertainty = _native_items(result.get("uncertainty"))
    export_warnings = _native_items(audit["reports"].get("export", {}).get("warnings")) if isinstance(audit["reports"].get("export"), dict) else []
    visual_observation_issues = [
        {"kind": "visual_observation_issue", "format": row.get("format"), "path": row.get("path"), "issue": observed_issue}
        for row in audit["validated_review_artifacts"] if isinstance(row, dict)
        for observed_issue in row.get("issues", [])
    ]
    uncertainty = _dedupe(preserved_uncertainty + model_uncertainty + [
        {"kind": "export", "warning": row} for row in export_warnings
    ] + [
        {"kind": "report_warning", "warning": row} for row in audit["warnings"]
    ] + visual_observation_issues + [
        {"kind": "technical_limit", "message": "Technical validation and Agent-observation binding do not establish scientific correctness."}
    ])

    editable_source = {
        "svg": str(svg_path), "model": str(model_path),
        "svg_sha256": audit["current_svg_sha256"],
        "model_sha256": audit["current_model_file_sha256"],
        "model_file_sha256": audit["current_model_file_sha256"],
        "canonical_model_sha256": audit["current_model_sha256"],
        "format": "SVG + experimental-apparatus-route/v1 JSON",
        "layers": ["regions", "groups", "relations", "entities", "datasets", "charts", "legend"],
        "text_editable": True, "whole_figure_raster": False,
        "editable_sources_and_companions": copy.deepcopy(audit["reports"].get("export", {}).get("editable_sources_and_companions", []))
        if isinstance(audit["reports"].get("export"), dict) else [],
    }
    put("editable_source", editable_source)
    put("exported_artifacts", audit["export_artifacts"])
    put("export_artifact", audit["export_artifacts"])
    png = next((row.get("path") for row in audit["export_artifacts"]
                if isinstance(row, dict) and row.get("format") == "png" and row.get("exists") is True), None)
    if "rendered_preview" in effective_set:
        put("rendered_preview", png if png is not None else empty_value(contract_specs.get("rendered_preview")))
        if png is None:
            reasons["rendered_preview"] = "No current actual PNG artifact passed export binding"
    content_map: dict[str, Any] = {
        "model": str(model_path), "model_file_sha256": audit["current_model_file_sha256"],
        "canonical_model_sha256": audit["current_model_sha256"],
        "counts": {key: len(model.get(key, [])) if isinstance(model.get(key, []), list) else 0 for key in CONTENT_KEYS},
        # Direct structured model rows preserve ports, evidence, dataset/CSV columns and chart data.
        **{key: copy.deepcopy(model.get(key, [])) for key in CONTENT_KEYS},
        "evidence_required": True,
    }
    put("content_map", content_map)
    put("entity_relation_table", content_map)

    report_map: dict[str, Any] = {
        "schema_version": "experimental-apparatus-finalization-report/v1",
        "ok": False,
        "model_check": str(model_check_path), "verification": str(verification_path),
        "svg_verification": str(verification_path), "export_report": str(export_path),
        "visual_review": str(review_path),
        "edit_report": str(edit_path) if edit_path else None,
        "model_check_ok": isinstance(audit["reports"].get("model_check"), dict) and audit["reports"]["model_check"].get("ok") is True,
        "svg_verification_ok": isinstance(audit["reports"].get("verification"), dict) and audit["reports"]["verification"].get("ok") is True,
        "export_ok": isinstance(audit["reports"].get("export"), dict) and audit["reports"]["export"].get("ok") is True,
        "visual_review_ok": isinstance(audit["reports"].get("visual_review"), dict) and audit["reports"]["visual_review"].get("ok") is True,
        "current": {
            "model": str(model_path), "source_index": str(index_path), "svg": str(svg_path),
            "model_file_sha256": audit["current_model_file_sha256"],
            "canonical_model_sha256": audit["current_model_sha256"],
            "source_index_file_sha256": audit["source_index_sha256"],
            "svg_file_sha256": audit["current_svg_sha256"],
        },
        "report_paths": audit["report_paths"], "report_file_sha256": audit["report_file_sha256"],
        "artifact_file_sha256": audit["artifact_file_sha256"],
        "validated_review_artifacts": audit["validated_review_artifacts"],
        "edit_preservation": audit["edit_preservation"],
        "unsupported_contract_features": unsupported,
        "scientific_correctness": "not_assessed",
        "errors": errors,
    }
    if edit_path:
        edit_report = audit["reports"].get("edit")
        report_map["edit_ok"] = isinstance(edit_report, dict) and edit_report.get("ok") is True
    put("verification_report", report_map)
    put("compliance_checks", report_map)

    # Base fields use the case's declared types too; native values remain in the shield for audit.
    result["sources"] = coerce(sources, contract_specs.get("sources"), "sources")
    result["uncertainty"] = coerce(uncertainty, contract_specs.get("uncertainty"), "uncertainty")
    reasons.pop("sources", None)
    reasons.pop("uncertainty", None)

    for field in effective_fields:
        if field in {"case_id", "status", "sources", "uncertainty", "change_records", "null_reasons"}:
            continue
        value = result.get(field)
        if field in changed or _substantive(value):
            reasons.pop(field, None)
        elif not _substantive(value):
            reasons.setdefault(field, "No deterministic semantic mapping; retain this original field as unproduced rather than infer case-specific data")
    unresolved = sorted(field for field in original_fields
                        if field not in {"case_id", "status", "sources", "uncertainty", "change_records", "null_reasons", "exceptions"}
                        and not _substantive(result.get(field)))
    if not sources:
        errors.append(issue("complete_sources_missing", "Complete result requires non-empty actual source index entries", "sources"))

    # Validate every original value, including None/False and recursively required children.
    for field in original_fields:
        if field in result:
            # The provisional running status is replaced below before its enum is validated.
            if field != "status":
                validate_value(result.get(field), contract_specs.get(field), field, errors)
        else:
            errors.append(issue("contract_field_missing", field, field))
    for field in BASE_FIELDS:
        if field != "status" and field in contract_specs and field in result:
            validate_value(result.get(field), contract_specs.get(field), field, errors)
    if unresolved:
        errors.append(issue("original_fields_unproduced", "Original fields still have typed empty/unproduced values",
                            fields=unresolved))
        for field in unresolved:
            reasons.setdefault(field, "Unproduced original contract field blocks complete status")

    existing_changes = _native_items(result.get("change_records"))
    # First status is provisional; all vocabulary failures themselves force partial.
    gate_ok = not errors and not unresolved and audit["ok"]
    desired_status = "complete" if gate_ok else "partial"
    raw_status = contract_specs.get("status")
    value_status = status_value(desired_status, raw_status)
    if _status_family(value_status) != desired_status:
        errors.append(issue("status_vocabulary_unsupported",
                            "Case status vocabulary cannot represent the required verdict; preserving an honest partial output",
                            expected=desired_status, allowed=enum_values(raw_status)))
        desired_status = "partial"
        value_status = status_value("partial", raw_status)
    if _status_family(value_status) != "partial" and desired_status == "partial":
        errors.append(issue("status_partial_vocabulary_unsupported", "No partial/failure status word is allowed by the case"))
        value_status = "partial"
    result["status"] = coerce(value_status, raw_status, "status")
    reasons.pop("status", None)
    reasons.pop("case_id", None)

    operation_inputs = [str(path) for path in supplied_inputs]
    change_record = {
        "timestamp_utc": utc_now(), "operation": "finalize_result_from_hash_bound_reports",
        "inputs": operation_inputs, "outputs": [str(result_path)],
        "status": desired_status,
        "details": f"Populated known fields: {', '.join(dict.fromkeys(changed))}; technical verdict {desired_status}; scientific correctness not assessed",
    }
    all_changes = existing_changes + [change_record]
    result["change_records"] = coerce(all_changes, contract_specs.get("change_records"), "change_records")
    reasons.pop("change_records", None)

    exceptions = _dedupe(_native_items(result.get("exceptions")) + uncertainty + errors)
    put("exceptions", exceptions)
    reasons["workflow_verdict"] = {
        "status": desired_status,
        "errors": copy.deepcopy(errors),
        "unsupported_contract_features": unsupported,
    }
    result["null_reasons"] = coerce(reasons, contract_specs.get("null_reasons"), "null_reasons")

    shield = {
        "schema_version": "experimental-apparatus-finalization-checks/v1",
        "created_at_utc": utc_now(),
        "ok": desired_status == "complete" and not errors and not unresolved and audit["ok"],
        "current_svg_path": str(svg_path), "current_model_path": str(model_path),
        "source_index_path": str(index_path),
        "current_svg_sha256": audit["current_svg_sha256"],
        "current_model_sha256": audit["current_model_sha256"],
        "current_model_file_sha256": audit["current_model_file_sha256"],
        "source_index_sha256": audit["source_index_sha256"],
        "report_paths": copy.deepcopy(audit["report_paths"]),
        "report_file_sha256": copy.deepcopy(audit["report_file_sha256"]),
        "artifact_file_sha256": copy.deepcopy(audit["artifact_file_sha256"]),
        "visual_review": {
            "path": str(review_path), "file_sha256": audit["report_file_sha256"].get("visual_review"),
            "input_observation_file_sha256": audit["reports"].get("visual_review", {}).get("input_observation_file_sha256")
            if isinstance(audit["reports"].get("visual_review"), dict) else None,
            "validated_artifacts": copy.deepcopy(audit["validated_review_artifacts"]),
            "observations_created_by_finalizer": False,
        },
        "mapped_fields": sorted(set(changed)), "unresolved_original_fields": unresolved,
        "unsupported_contract_features": unsupported,
        "verdict": {
            "status": desired_status, "technical_completeness_only": True,
            "scientific_correctness": "not_assessed", "errors": copy.deepcopy(errors),
            "warnings": copy.deepcopy(audit["warnings"]),
        },
    }
    result["__finalization_checks"] = shield
    result["uncertainty"] = coerce(_dedupe(uncertainty + [
        {"kind": "finalization", "errors": copy.deepcopy(errors)}
    ] if errors else uncertainty), contract_specs.get("uncertainty"), "uncertainty")

    # Revalidate after final base/alias coercion. Any new structural error downgrades status and is recorded.
    final_structural: list[dict[str, Any]] = []
    for field in original_fields:
        if field in result:
            validate_value(result.get(field), contract_specs.get(field), field, final_structural)
    for field in BASE_FIELDS:
        if field in contract_specs and field in result:
            validate_value(result.get(field), contract_specs.get(field), field, final_structural)
    if final_structural:
        new_errors = [row for row in _dedupe(final_structural) if row not in errors]
        if new_errors:
            errors.extend(new_errors)
        desired_status = "partial"
        result["status"] = status_value("partial", raw_status)
        if _status_family(result["status"]) != "partial":
            result["status"] = "partial"
        shield["ok"] = False
        shield["verdict"]["status"] = "partial"
        shield["verdict"]["errors"] = copy.deepcopy(errors)
        change_record["status"] = "partial"
        change_record["details"] += "; downgraded after final recursive contract validation"
        result["change_records"] = coerce(all_changes, contract_specs.get("change_records"), "change_records")
        result["uncertainty"] = coerce(_dedupe(_native_items(result.get("uncertainty")) + [
            {"kind": "final_contract_validation", "errors": copy.deepcopy(new_errors)}
        ]), contract_specs.get("uncertainty"), "uncertainty")
        if "exceptions" in effective_set:
            result["exceptions"] = coerce(_dedupe(_native_items(result.get("exceptions")) + copy.deepcopy(new_errors)),
                                          contract_specs.get("exceptions"), "exceptions")
        reasons["workflow_verdict"] = {"status": "partial", "errors": copy.deepcopy(errors)}
        result["null_reasons"] = coerce(reasons, contract_specs.get("null_reasons"), "null_reasons")

    # Keep the user-facing report map synchronized with the final verdict without changing its declared type.
    report_map["ok"] = shield["ok"]
    report_map["errors"] = copy.deepcopy(errors)
    report_map["status"] = desired_status
    put("verification_report", report_map)
    put("compliance_checks", report_map)
    # put() may clear only its own reasons; all other limitations remain.
    result["null_reasons"] = coerce(reasons, contract_specs.get("null_reasons"), "null_reasons")

    dump_json(result_path, result)
    concise = {
        "result": str(result_path), "status": desired_status, "status_value": result.get("status"),
        "ok": shield["ok"], "unresolved_original_fields": unresolved,
        "errors": errors, "unsupported_contract_features": unsupported,
        "scientific_correctness": "not_assessed",
    }
    print(json.dumps(concise, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if desired_status == "complete" and shield["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
