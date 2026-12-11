#!/usr/bin/env python3
"""Shared standard-library helpers for apparatus and technical-route figures."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "experimental-apparatus-route/v1"
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
RELATION_TYPES = {
    "activates", "inhibits", "binds", "modifies", "transports",
    "precedes", "indirect", "associated", "controls",
}
DIRECTIONS = {"forward", "reverse", "bidirectional", "undirected", "unknown"}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: str | Path) -> str:
    path = Path(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def json_sha256(value: Any) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def source_extraction_sha256(record: dict[str, Any]) -> str:
    return json_sha256({"schema": "source-extraction-metadata/v1", "source_sha256": record.get("sha256"), "extractor": record.get("extractor"), "lines": record.get("lines", []), "pages": record.get("pages", [])})


def load_json(path: str | Path) -> Any:
    def rejected(literal: str) -> None:
        raise ValueError(f"Non-finite JSON number {literal!r} is not part of the supported JSON contract")
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle, parse_constant=rejected)


def dump_json(path: str | Path, data: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def norm_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def issue(code: str, message: str, path: str | None = None, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"code": code, "message": message}
    if path:
        row["path"] = path
    row.update(extra)
    return row


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(ID_RE.fullmatch(value))


def evidence_attr(evidence: list[dict[str, Any]]) -> str:
    return json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def collect_output_fields(contract: Any) -> list[str]:
    if isinstance(contract, dict):
        fields = list(contract.keys())
    elif isinstance(contract, list):
        fields = []
        for item in contract:
            if isinstance(item, str):
                fields.append(item)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                fields.append(item["name"])
    elif isinstance(contract, str):
        fields = [contract]
    else:
        fields = []
    return list(dict.fromkeys(field for field in fields if field))


def default_fields() -> list[str]:
    return [
        "case_id", "status", "editable_source", "export_artifact", "content_map",
        "compliance_checks", "exceptions", "exported_artifacts", "rendered_preview",
        "entity_relation_table", "verification_report", "sources", "uncertainty",
        "change_records", "null_reasons",
    ]
