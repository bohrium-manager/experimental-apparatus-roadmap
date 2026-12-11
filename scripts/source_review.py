#!/usr/bin/env python3
"""Bind Agent-authored source-image observations to a fresh indexed file/page."""
from __future__ import annotations

import argparse
import copy
import json
import re
from pathlib import Path

from common import dump_json, load_json, sha256_file, utc_now

SCHEMA = "experimental-apparatus-source-observation/v1"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True)
    parser.add_argument("--review", required=True, help="Agent-authored source image observations; this tool cannot write them")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    index_path, review_path, out = Path(args.index).resolve(), Path(args.review).resolve(), Path(args.out).resolve()
    errors: list[dict[str, str]] = []
    result = None
    try:
        if out in {index_path, review_path} or out.is_relative_to(Path("/input")):
            raise ValueError("Protected source index/review/input must not be overwritten")
        if out == index_path or out == review_path:
            raise ValueError("Choose a separate reviewed source-index output")
        index = copy.deepcopy(load_json(index_path))
        result = index
        review = load_json(review_path)
        if review.get("schema_version") != SCHEMA or review.get("reviewer") != "agent" or review.get("performed") is not True:
            errors.append({"code": "agent_observation_required", "message": "An actual Agent must set reviewer=agent and performed=true after reading the source page; this tool never sets them"})
        if not isinstance(review.get("observations"), list) or not review["observations"] or any(not isinstance(row, dict) or not isinstance(row.get("quote"), str) or not row.get("quote", "").strip() for row in review["observations"]):
            errors.append({"code": "source_observations_empty", "message": "Non-empty literal quote observations supplied by the Agent are required"})
        if not isinstance(review.get("issues"), list):
            errors.append({"code": "source_observation_issues_invalid", "message": "issues must be an explicit array, including unresolved/illegible items"})
        digest = review.get("source_sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            errors.append({"code": "source_sha256_invalid", "message": "Expected lowercase source SHA-256"})
        matches = [row for row in index.get("files", []) if isinstance(row, dict) and (row.get("sha256") == digest or row.get("path") == review.get("source_path") or row.get("input_path") == review.get("source_path"))]
        if len(matches) != 1:
            errors.append({"code": "source_selection_ambiguous", "message": f"Expected one matching selected source, got {len(matches)}"})
        locator = review.get("locator", "")
        match = re.fullmatch(r"(.+)#page=(\d+)", locator) if isinstance(locator, str) else None
        if not match:
            errors.append({"code": "source_page_locator_invalid", "message": "Locator must identify a physical source#page=N"})
        record = matches[0] if len(matches) == 1 else None
        if record is not None:
            source_file = Path(record.get("input_path", "")).resolve()
            if not source_file.is_file() or sha256_file(source_file) != record.get("sha256"):
                errors.append({"code": "source_current_hash_mismatch", "message": "Current source file differs from its indexed hash"})
            if review.get("source_path") not in {record.get("path"), record.get("input_path")}:
                errors.append({"code": "source_identity_mismatch", "message": "Observation path must identify the indexed source literally or by its actual resolved input path"})
            preview = review.get("preview", {})
            preview_path = Path(preview.get("path", "")).resolve() if isinstance(preview, dict) and isinstance(preview.get("path"), str) else None
            if preview_path is None or not preview_path.is_file() or sha256_file(preview_path) != preview.get("sha256"):
                errors.append({"code": "observed_preview_missing_or_changed", "message": "The observed image must exist and match the declared current hash"})
            if preview_path and source_file.suffix.lower() != ".pdf" and preview_path != source_file:
                errors.append({"code": "native_image_preview_mismatch", "message": "Native image observations must use the actual indexed source image as preview"})
            if match and match.group(1) not in {record.get("path"), record.get("input_path")}:
                errors.append({"code": "source_locator_path_mismatch", "message": "Locator path does not match the selected indexed source"})
            if source_file.suffix.lower() == ".pdf":
                if not match or not 1 <= int(match.group(2)) <= int(record.get("page_count", 0)):
                    errors.append({"code": "source_page_out_of_range", "message": "Physical source page is outside indexed bound page range"})
                preview_report = Path(str(review.get("preview_report", ""))).resolve()
                if not preview_report.is_file():
                    errors.append({"code": "source_preview_report_missing", "message": "A PDF source observation binds the actual source_preview report"})
                else:
                    report = load_json(preview_report)
                    expected_page = int(match.group(2)) if match else None
                    if (report.get("schema_version") != "experimental-apparatus-source-preview/v1" or report.get("ok") is not True
                        or Path(report.get("source_path", "")).resolve() != source_file or report.get("source_sha256") != record.get("sha256")
                        or report.get("page") != expected_page or preview_path is None or Path(report.get("output_image", "")).resolve() != preview_path
                        or report.get("output_image_sha256") != preview.get("sha256")):
                        errors.append({"code": "source_preview_binding_mismatch", "message": "Preview report does not bind the current PDF, physical page, image hash and observation"})
            elif match and int(match.group(2)) != 1:
                errors.append({"code": "native_image_page_invalid", "message": "Stand-alone source images use #page=1"})
            if not errors:
                normalized = {"locator": f"{record['path']}#page={int(match.group(2))}", "source_sha256": record["sha256"], "reviewer": "agent", "performed": True, "observations": review["observations"], "issues": review["issues"], "preview": {"path": str(preview_path), "sha256": preview["sha256"]}, "input_observation_file_sha256": sha256_file(review_path), "evidence_boundary": "Agent observations bound by this tool do not prove scientific entailment or absence of other source content"}
                record.setdefault("agent_visual_reviews", []).append(normalized)
                record["status"] = "agent_reviewed"
        else:
            # No fabricated record when hash/source is unknown.
            pass
    except Exception as exc:
        errors.append({"code": "source_review_failed", "message": f"{type(exc).__name__}: {exc}"[:1500]})
    if result is None:
        try:
            result = copy.deepcopy(load_json(index_path))
        except Exception:
            result = {"schema_version": "experimental-apparatus-source-index/v1", "files": []}
    result["visual_source_review"] = {"ok": not errors, "checked_at_utc": utc_now(), "input_index": str(index_path), "input_observation": str(review_path), "input_observation_sha256": sha256_file(review_path) if review_path.is_file() else None, "errors": errors, "boundary": "Binds agent observations; does not transform or assess the scientific content"}
    dump_json(out, result)
    print(json.dumps({"ok": not errors, "out": str(out), "errors": errors}, ensure_ascii=False))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
