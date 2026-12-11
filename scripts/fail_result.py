#!/usr/bin/env python3
"""Record a real input/tool failure without erasing the original result contract."""
from __future__ import annotations

import argparse
from pathlib import Path

from common import dump_json, load_json, sha256_file, utc_now
from output_contract import coerce, specs, status_value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--stage", required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--message", required=True)
    parser.add_argument("--field", action="append", default=[])
    args = parser.parse_args()
    case_file = Path(args.case).resolve()
    result_file = Path(args.result).resolve()
    if result_file == case_file or result_file.is_relative_to(Path("/input")):
        raise ValueError("Refusing to overwrite the input case or /input source tree")
    case = load_json(case_file)
    result = load_json(result_file)
    if not isinstance(result, dict):
        raise ValueError("Initialize result.json before recording a failure")
    contract_specs = specs(case.get("output_contract"))
    expected_id = case.get("case_id", case.get("id"))
    if result.get("case_id") != expected_id:
        raise ValueError("Failure record must preserve this case_id; refusing to mix result files")
    provenance = result.setdefault("__workflow_provenance", {})
    linked_case = provenance.get("source_case")
    if linked_case and Path(linked_case).resolve() != case_file:
        raise ValueError("The result belongs to another input case")
    linked_hash = provenance.get("source_case_sha256")
    if linked_hash and linked_hash != sha256_file(case_file):
        raise ValueError("The input case changed after result initialization; do not mix tx history")
    unknown_fields = sorted(set(args.field) - set(contract_specs))
    if unknown_fields:
        raise ValueError(f"Failure null_reasons must name original contract fields, got {unknown_fields}")
    failure = {
        "timestamp_utc": utc_now(), "stage": args.stage, "code": args.code,
        "message": args.message[:6000], "status": "failed_input",
    }
    result["status"] = status_value("failed_input", contract_specs.get("status"))
    reasons = result.get("null_reasons")
    if not isinstance(reasons, dict):
        raise ValueError("A null_reasons object is required for honest failure reporting")
    reasons["workflow_failure"] = {"stage": args.stage, "code": args.code, "reason": args.message[:6000]}
    for field in args.field:
        reasons[field] = f"Phase {args.stage} failed with {args.code}: {args.message[:2000]}"
        # null is used only where the actual field type permits it; typed empty
        # objects/arrays never masquerade as completed data.
        value = result.get(field)
        if isinstance(value, list):
            value.clear()
        elif isinstance(value, dict):
            value.clear()
    records = result.setdefault("__failure_records", [])
    if isinstance(records, list):
        records.append(failure)
    provenance.update(source_case=str(case_file), source_case_sha256=sha256_file(case_file), last_failure=failure)
    uncertainty = result.get("uncertainty", [])
    if isinstance(uncertainty, list):
        uncertainty.append(failure)
    elif isinstance(uncertainty, dict):
        rows = uncertainty.setdefault("items", [])
        if isinstance(rows, list):
            rows.append(failure)
    changes = result.get("change_records")
    if isinstance(changes, list):
        changes.append({"timestamp_utc": utc_now(), "operation": "record_failure", "stage": args.stage, "code": args.code, "status": "failed_input"})
    dump_json(result_file, result)
    print({"result": str(result_file), "status": "failed_input", "code": args.code})
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
