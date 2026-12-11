#!/usr/bin/env python3
"""Validate agent-authored visual observations against a current export report.

This command is not a visual observer. It never creates observations, changes an
observed flag, or decides whether the scientific content of a figure is correct.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

INPUT_SCHEMA = "experimental-apparatus-visual-review/v1"
OUTPUT_SCHEMA = "experimental-apparatus-visual-review-validation/v1"
HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def issue(code: str, message: str, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"code": code, "message": message}
    row.update(extra)
    return row


def canonical(raw: Any) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return Path(raw).resolve()
    except (OSError, RuntimeError):
        return None


def validation_skeleton(input_hash: str | None, review_path: Path | None = None) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA,
        "input_observation_file": str(review_path) if review_path is not None else None,
        "validated_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "ok": False,
        "current_svg_sha256": None,
        "input_observation_file_sha256": input_hash,
        "validated_artifacts": [],
        "observations": [],
        "issues": [],
        "bounds": {
            "tool_is_visual_observer": False,
            "technical_bindings_checked": [
                "export request and artifact coverage",
                "resolved artifact paths",
                "current artifact and input-observation SHA-256 values",
                "current input SVG SHA-256",
                "agent reviewer/performed/observed declarations",
                "non-empty agent-authored observation arrays",
            ],
            "scientific_entailment_checked": False,
            "statement": "Validation binds existing agent observations to files; it does not observe pixels, assess scientific correctness, or establish scientific entailment.",
        },
    }


def validate(export_path: Path, review_path: Path) -> dict[str, Any]:
    input_hash: str | None = None
    try:
        input_hash = sha256_file(review_path)
    except OSError as exc:
        result = validation_skeleton(None, review_path)
        result["issues"].append(issue("observation_file_unreadable", f"{type(exc).__name__}: {exc}", path=str(review_path)))
        return result
    result = validation_skeleton(input_hash, review_path)
    issues = result["issues"]

    try:
        export = load_json(export_path)
    except Exception as exc:
        issues.append(issue("export_report_unreadable", f"{type(exc).__name__}: {exc}", path=str(export_path)))
        return result
    try:
        review = load_json(review_path)
    except Exception as exc:
        issues.append(issue("observation_json_unreadable", f"{type(exc).__name__}: {exc}", path=str(review_path)))
        return result
    if not isinstance(export, dict):
        issues.append(issue("export_report_schema", "Export report must be a JSON object"))
        return result
    if not isinstance(review, dict):
        issues.append(issue("review_schema", "Observation evidence must be a JSON object"))
        return result

    if export.get("schema_version") != "experimental-apparatus-export/v1":
        issues.append(issue("export_report_schema", "Expected experimental-apparatus-export/v1"))
    if export.get("ok") is not True:
        issues.append(issue("export_not_ok", "Only a successful current export can supply review artifacts"))
    if review.get("schema_version") != INPUT_SCHEMA:
        issues.append(issue("review_schema_mismatch", f"Expected {INPUT_SCHEMA}",
                            actual=review.get("schema_version")))
    if review.get("reviewer") != "agent":
        issues.append(issue("reviewer_mismatch", "reviewer must be exactly 'agent'"))
    if review.get("performed") is not True:
        issues.append(issue("review_not_performed", "performed must be the boolean true; it is never inferred by this tool"))

    svg_hash = export.get("current_svg_sha256") or export.get("input_svg_sha256")
    if isinstance(svg_hash, str) and HASH_RE.fullmatch(svg_hash):
        result["current_svg_sha256"] = svg_hash
    else:
        issues.append(issue("export_svg_hash_missing", "Export report needs a lowercase current SVG SHA-256"))
        svg_hash = None
    if review.get("svg_sha256") != svg_hash:
        issues.append(issue("svg_hash_mismatch", "Observation svg_sha256 does not match the current export SVG hash",
                            expected=svg_hash, actual=review.get("svg_sha256")))
    svg_path = canonical(export.get("input_svg"))
    if svg_path is None or not svg_path.is_file():
        issues.append(issue("current_svg_missing", "The current export input SVG is missing", path=export.get("input_svg")))
    else:
        actual_svg_hash = sha256_file(svg_path)
        if actual_svg_hash != svg_hash:
            issues.append(issue("current_svg_hash_mismatch", "Export SVG hash no longer matches the SVG on disk",
                                expected=svg_hash, actual=actual_svg_hash))

    requested = export.get("requested") if isinstance(export.get("requested"), dict) else {}
    expected_formats = [fmt for fmt, key in (("png", "png_300dpi"), ("pdf", "pdf")) if requested.get(key) is True]
    if not expected_formats:
        issues.append(issue("export_no_requested_artifacts", "Export request must include at least one actual PDF or PNG artifact"))
    export_rows = export.get("artifacts") if isinstance(export.get("artifacts"), list) else []
    expected_rows = [row for row in export_rows if isinstance(row, dict) and row.get("format") in {"png", "pdf"}]
    if len(expected_rows) != len(expected_formats) or {row.get("format") for row in expected_rows} != set(expected_formats):
        issues.append(issue("export_artifact_set_mismatch", "Export artifacts do not exactly cover the requested PDF/PNG outputs",
                            expected_formats=expected_formats))
    review_rows = review.get("artifacts")
    if not isinstance(review_rows, list):
        issues.append(issue("review_artifacts_missing", "artifacts must be an array"))
        review_rows = []

    reviewed_by_path: dict[Path, dict[str, Any]] = {}
    for index, row in enumerate(review_rows):
        if not isinstance(row, dict):
            issues.append(issue("review_artifact_type", "Each review artifact must be an object", index=index))
            continue
        path = canonical(row.get("path"))
        if path is None:
            issues.append(issue("review_artifact_path_missing", "Every review artifact needs a real path", index=index))
            continue
        if path in reviewed_by_path:
            issues.append(issue("review_artifact_duplicate", "Duplicate observation path", path=str(path)))
        else:
            reviewed_by_path[path] = row

    matched_review_paths: set[Path] = set()
    for expected in expected_rows:
        fmt = expected.get("format")
        path = canonical(expected.get("path"))
        if path is None:
            issues.append(issue("export_artifact_path_missing", "Export artifact path is missing", format=fmt))
            continue
        local_issues: list[dict[str, Any]] = []
        review_row = reviewed_by_path.get(path)
        matched_review_paths.add(path)
        if review_row is None:
            issues.append(issue("observation_coverage_missing", "No observation covers a requested actual artifact",
                                path=str(path), format=fmt))
            local_issues.append(issue("observation_coverage_missing", "Requested artifact is not covered"))
        else:
            if review_row.get("observed") is not True:
                local_issues.append(issue("artifact_not_observed", "observed must be the boolean true; this tool does not set it"))
            observations = review_row.get("observations")
            if (not isinstance(observations, list) or not observations or
                    any(not isinstance(item, str) or not item.strip() for item in observations)):
                local_issues.append(issue("observations_empty_or_invalid", "observations must be a non-empty array of non-empty concrete observation strings"))
            if not isinstance(review_row.get("issues"), list):
                local_issues.append(issue("observed_issues_invalid", "issues must be an array supplied by the agent"))

        if expected.get("exists") is not True or expected.get("compliant") is not True:
            local_issues.append(issue("export_artifact_not_compliant", "Export artifact must exist and be compliant"))
        if not path.is_file():
            local_issues.append(issue("artifact_missing", "Actual exported artifact is missing", path=str(path)))
            actual_hash = None
        else:
            try:
                actual_hash = sha256_file(path)
            except OSError as exc:
                actual_hash = None
                local_issues.append(issue("artifact_unreadable", f"{type(exc).__name__}: {exc}", path=str(path)))
        expected_hash = expected.get("sha256")
        if not isinstance(expected_hash, str) or not HASH_RE.fullmatch(expected_hash):
            local_issues.append(issue("export_artifact_hash_missing", "Export report artifact needs a lowercase SHA-256"))
        if actual_hash != expected_hash:
            local_issues.append(issue("current_artifact_hash_mismatch", "Artifact on disk differs from the export report",
                                      expected=expected_hash, actual=actual_hash, path=str(path)))
        if review_row is not None and review_row.get("sha256") != actual_hash:
            local_issues.append(issue("review_artifact_hash_mismatch", "Observation artifact SHA-256 differs from the actual file",
                                      expected=actual_hash, actual=review_row.get("sha256"), path=str(path)))
        if expected.get("source_svg_sha256") != svg_hash:
            local_issues.append(issue("artifact_svg_binding_mismatch", "Export artifact is not bound to the current SVG hash", path=str(path)))

        if local_issues:
            issues.extend(local_issues)
            continue
        # All predicates above established these values; no observed/observation text is generated here.
        validated_observations = list(review_row["observations"])
        validated = {
            "path": str(path), "format": fmt, "sha256": actual_hash,
            "observed": review_row["observed"], "observations": validated_observations,
            "issues": list(review_row["issues"]),
        }
        result["validated_artifacts"].append(validated)
        result["observations"].extend(validated_observations)

    expected_paths = {canonical(row.get("path")) for row in expected_rows}
    for path in sorted(set(reviewed_by_path) - matched_review_paths, key=str):
        if path not in expected_paths:
            issues.append(issue("unexpected_observation_artifact", "Observation references an artifact outside the current requested export",
                                path=str(path)))
    if len(result["validated_artifacts"]) != len(expected_formats):
        issues.append(issue("validated_artifact_coverage", "All requested actual PDF/PNG artifacts must pass binding and observation checks",
                            expected=len(expected_formats), actual=len(result["validated_artifacts"])))
    # Deduplicate repeated coverage diagnostics without changing their technical meaning.
    unique_issues: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in issues:
        key = json.dumps(row, ensure_ascii=False, sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique_issues.append(row)
    result["issues"] = unique_issues
    result["ok"] = not unique_issues
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-report", required=True)
    parser.add_argument("--review", required=True, help="Agent-authored raw observation JSON; never generated by this tool")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    export_path = Path(args.export_report).resolve()
    review_path = Path(args.review).resolve()
    out = Path(args.out).resolve()
    if out in {export_path, review_path}:
        result = validation_skeleton(None, review_path)
        result["issues"].append(issue("output_would_overwrite_input", "--out must differ from --export-report and --review"))
    else:
        result = validate(export_path, review_path)
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("w", encoding="utf-8") as handle:
                json.dump(result, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
        except OSError as exc:
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}", "out": str(out)}, ensure_ascii=False))
            return 2
    print(json.dumps({"ok": result["ok"], "current_svg_sha256": result["current_svg_sha256"],
                      "input_observation_file_sha256": result["input_observation_file_sha256"],
                      "validated_artifact_count": len(result["validated_artifacts"]),
                      "issues": result["issues"], "out": str(out)}, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
