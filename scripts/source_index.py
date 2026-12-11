#!/usr/bin/env python3
"""Index actual source files with hashes, lines, and PDF page boundaries."""
from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from common import dump_json, load_json, sha256_file, source_extraction_sha256, utc_now

TEXT_SUFFIXES = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".svg", ".yaml",
    ".yml", ".toml", ".html", ".htm", ".tex", ".r", ".py",
}


def check_env() -> int:
    commands = ["pdftotext", "pdftoppm", "pdfinfo", "pdffonts", "libreoffice", "fc-match"]
    report: dict[str, Any] = {
        "schema_version": "experimental-apparatus-environment/v1",
        "checked_at_utc": utc_now(),
        "python": sys.version.split()[0],
        "commands": {name: shutil.which(name) for name in commands},
        "python_modules": {
            "cairosvg": importlib.util.find_spec("cairosvg") is not None,
            "Pillow": importlib.util.find_spec("PIL") is not None,
            "fontTools": importlib.util.find_spec("fontTools") is not None,
        },
        "notes": [
            "Indexing and model validation use the Python standard library; measured SVG text layout additionally requires Pillow, fontTools and fc-match.",
            "PDF input requires pdftotext or an Agent-provided actual PDF extraction/OCR step.",
            "PNG/PDF export requires a real PDF renderer plus pdftoppm and validity checks through pdfinfo; CairoSVG is preferred, LibreOffice is supported as fallback.",
        ],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def iter_files(inputs: list[str]) -> list[tuple[Path, str]]:
    rows: list[tuple[Path, str]] = []
    single_file = len(inputs) == 1 and Path(inputs[0]).is_file()
    for raw in inputs:
        source = Path(raw).resolve()
        if source.is_file():
            rows.append((source, source.name))
        elif source.is_dir():
            prefix = "" if len(inputs) == 1 else source.name
            for path in sorted(source.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    rel = path.relative_to(source).as_posix()
                    rows.append((path, f"{prefix}/{rel}" if prefix else rel))
        else:
            rows.append((source, source.name))
    if single_file:
        return rows
    seen: set[str] = set()
    unique: list[tuple[Path, str]] = []
    for path, rel in rows:
        key = f"{path.resolve()}|{rel}"
        if key not in seen:
            seen.add(key)
            unique.append((path, rel))
    return unique


def line_rows(text: str) -> list[dict[str, Any]]:
    return [{"line": index, "text": line} for index, line in enumerate(text.splitlines(), 1)]


def extract_pdf(path: Path) -> tuple[list[dict[str, Any]], str | None, str | None, dict[str, Any]]:
    executable = shutil.which("pdftotext")
    if not executable:
        return [], "unavailable", "pdftotext not found; use actual PDF extraction or OCR and record the gap"
    proc = subprocess.run(
        [executable, "-layout", str(path), "-"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120, check=False,
    )
    if proc.returncode != 0:
        return [], "error", f"pdftotext exit {proc.returncode}: {proc.stderr.strip()[:1000]}"
    chunks = proc.stdout.split("\f")
    if chunks and not chunks[-1].strip():
        chunks = chunks[:-1]
    pages = [
        {"page": number, "lines": line_rows(text)}
        for number, text in enumerate(chunks, 1)
        if text.strip()
    ]
    empty_pages = [number for number, text in enumerate(chunks, 1) if not text.strip()]
    extraction_note = {"page_count": len(chunks), "empty_text_pages": empty_pages}
    if not pages:
        return [], "empty_text", "No PDF text layer extracted; actual source-image review or OCR is required for scanned pages", extraction_note
    if empty_pages:
        return pages, "pdftotext", f"Pages without a text layer require actual source-image review when used: {empty_pages}", extraction_note
    return pages, "pdftotext", None, extraction_note


def index_one(path: Path, rel: str) -> dict[str, Any]:
    record: dict[str, Any] = {
        "path": rel,
        "input_path": str(path),
        "status": "pending",
        "suffix": path.suffix.lower(),
        "pages": [],
        "lines": [],
        "warnings": [],
    }
    if not path.is_file():
        record.update(status="error", error="Input file does not exist")
        return record
    try:
        record["sha256"] = sha256_file(path)
        record["size_bytes"] = path.stat().st_size
        if path.suffix.lower() == ".pdf":
            pages, extractor, error, extraction_note = extract_pdf(path)
            record["pages"] = pages
            record.update(extraction_note)
            record["extractor"] = extractor
            if error:
                record["status"] = "partial" if pages else "error"
                record["error"] = error
            else:
                record["status"] = "ok"
        elif path.suffix.lower() in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8-sig", errors="strict")
            record["lines"] = line_rows(text)
            record["extractor"] = "utf-8-strict"
            record["status"] = "ok"
        else:
            record["status"] = "binary_unparsed"
            record["extractor"] = None
            record["warnings"].append("Binary format indexed by hash only; use an actual format-specific parser when needed")
    except Exception as exc:
        record["status"] = "error"
        record["error"] = f"{type(exc).__name__}: {exc}"
    record["content_extraction_sha256"] = source_extraction_sha256(record)
    return record


CONTROL_ROLES = {"task", "instruction", "workorder", "output_contract", "case"}
CONTROL_NAMES = {"case.json", "task.md", "readme.md"}


def is_control_path(path: Path) -> bool:
    lowered = path.name.lower()
    return lowered in CONTROL_NAMES or "workorder" in lowered or ("work-order" in lowered)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", action="append", default=[], help="Actual file or directory; repeatable")
    parser.add_argument("--manifest", help="Agent-authored JSON with sources[] after reading case/task roles; repeat sources as path strings or {path,role} objects")
    parser.add_argument("--out", help="Output source_index.json")
    parser.add_argument("--check-env", action="store_true")
    args = parser.parse_args()
    if args.check_env:
        return check_env()
    if not args.input or not args.out:
        parser.error("--input and --out are required unless --check-env is used")
    selection_errors: list[str] = []
    excluded: list[dict[str, str]] = []
    candidates = iter_files(args.input)
    directory_supplied = any(Path(raw).is_dir() for raw in args.input)
    explicit: set[Path] | None = None
    if args.manifest:
        manifest = load_json(args.manifest)
        if not isinstance(manifest, dict) or not isinstance(manifest.get("sources"), list) or not manifest["sources"]:
            raise ValueError("Source manifest must contain a non-empty sources[] reviewed against actual case/task roles")
        explicit = set()
        for pos, item in enumerate(manifest["sources"]):
            item_path, role = (item if isinstance(item, str) else item.get("path") if isinstance(item, dict) else None), item.get("role") if isinstance(item, dict) else None
            if not isinstance(item_path, str) or not item_path:
                raise ValueError(f"sources[{pos}] requires a path")
            if role is not None and (not isinstance(role, str) or role.strip().lower() in CONTROL_ROLES):
                raise ValueError(f"sources[{pos}] cannot declare a task/workorder/control role as scientific source")
            source = Path(item_path)
            if not source.is_absolute() and Path(item_path).parent == Path("."):
                # Match the normal source_index relative filename convention; the
                # Agent may instead give a manifest-relative or absolute path.
                matching = [path for path, rel in candidates if rel == item_path or path.name == item_path]
                if len(matching) == 1:
                    source = matching[0]
                elif not source.exists():
                    source = Path(args.manifest).resolve().parent / source
            source = source.resolve()
            if is_control_path(source):
                selection_errors.append(f"Control/workorder path excluded: {source}")
            else:
                explicit.add(source)
    if explicit is None:
        if directory_supplied:
            selection_status = "review_required"
        else:
            selection_status = "explicit_file_list"
    else:
        selection_status = "explicit_file_manifest"
    selected: list[tuple[Path, str]] = []
    for path, rel in candidates:
        if is_control_path(path):
            excluded.append({"path": str(path), "reason": "task/case/workorder metadata are not scientific source material"})
            continue
        if explicit is not None and path not in explicit:
            excluded.append({"path": str(path), "reason": "not selected by the explicit scientific-source manifest"})
            continue
        selected.append((path, rel))
    if explicit is not None:
        present = {path for path, _ in selected}
        for missing in sorted(explicit - present, key=str):
            selection_errors.append(f"Manifest source is absent from supplied input candidates: {missing}")
    records = [index_one(path, rel) for path, rel in selected]
    report = {
        "schema_version": "experimental-apparatus-source-index/v1",
        "created_at_utc": utc_now(),
        "inputs": args.input,
        "source_selection_status": selection_status,
        "source_selection_errors": selection_errors,
        "excluded_inputs": excluded,
        "source_manifest": str(Path(args.manifest).resolve()) if args.manifest else None,
        "files": records,
        "summary": {
            "files": len(records),
            "ok": sum(row["status"] == "ok" for row in records),
            "partial": sum(row["status"] == "partial" for row in records),
            "errors": sum(row["status"] == "error" for row in records) + len(selection_errors),
            "binary_unparsed": sum(row["status"] == "binary_unparsed" for row in records),
            "excluded_metadata_or_unselected": len(excluded),
        },
    }
    dump_json(args.out, report)
    print(json.dumps({"out": str(Path(args.out).resolve()), "summary": report["summary"], "source_selection_status": selection_status}, ensure_ascii=False))
    return 1 if report["summary"]["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
