#!/usr/bin/env python3
"""Create an honest, contract-complete running result before expensive work."""
from __future__ import annotations

import argparse
from pathlib import Path

from common import collect_output_fields, default_fields, dump_json, load_json, sha256_file, utc_now
from output_contract import coerce, empty_value, specs, status_value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    case = load_json(args.case)
    if not isinstance(case, dict):
        raise ValueError("case.json must contain a JSON object")
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    contract = case.get("output_contract")
    fields = collect_output_fields(contract)
    if not fields:
        fields = default_fields()
    required = ["case_id", "status", "sources", "uncertainty", "change_records", "null_reasons"]
    for field in required:
        if field not in fields:
            fields.append(field)
    contract_specs = specs(contract)
    result = {
        field: coerce(empty_value(contract_specs.get(field)), contract_specs.get(field), field)
        if field in contract_specs else None
        for field in fields
    }
    result.update({
        "case_id": case.get("case_id", case.get("id")),
        "status": status_value("running", contract_specs.get("status")),
        "sources": coerce([], contract_specs.get("sources"), "sources"),
        "uncertainty": coerce([], contract_specs.get("uncertainty"), "uncertainty"),
        "change_records": coerce([{
            "timestamp_utc": utc_now(),
            "operation": "initialize_result",
            "inputs": [str(Path(args.case).resolve())],
            "outputs": [str((output / "result.json").resolve())],
            "status": "success",
            "details": "Created running scaffold with all original output_contract fields and declared JSON types",
        }], contract_specs.get("change_records"), "change_records"),
        "null_reasons": {},
        "__workflow_provenance": {
            "schema_version": "apparatus-result-provenance/v1",
            "source_case": str(Path(args.case).resolve()),
            "source_case_sha256": sha256_file(Path(args.case).resolve()),
            "original_output_contract": case.get("output_contract"),
        },
    })
    if not isinstance(result["null_reasons"], dict):
        raise ValueError("result.json requires a null_reasons object for honest partial results")
    for field in fields:
        if field not in {"case_id", "status", "sources", "uncertainty", "change_records", "null_reasons"}:
            result["null_reasons"][field] = "Pending actual source analysis, rendering, export, or verification"
    dump_json(output / "result.json", result)
    print(str((output / "result.json").resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
