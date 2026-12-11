#!/usr/bin/env python3
"""Rasterize an actual indexed PDF page for Agent source observation; never infer labels."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

from common import dump_json, load_json, sha256_file, utc_now


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--page", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--dpi", type=int, choices=[150, 180, 240, 300], default=180)
    args = parser.parse_args()
    index_path = Path(args.index).resolve()
    out = Path(args.out).resolve()
    report_path = Path(args.report).resolve()
    pdf = Path(args.source).resolve()
    report: dict = {"schema_version": "experimental-apparatus-source-preview/v1", "created_at_utc": utc_now(), "input_index": str(index_path), "source_path": str(pdf), "source_sha256": None, "page": args.page, "requested_dpi": args.dpi, "output_image": str(out), "output_image_sha256": None, "ok": False, "issues": [], "evidence_boundary": "This tool rasterizes a source page; it does not observe, transcribe, OCR or assess scientific claims."}
    try:
        if pdf.suffix.lower() != ".pdf" or not pdf.is_file() or pdf.is_relative_to(out):
            raise ValueError("--source must be an actual PDF and cannot contain the output image")
        if out.is_relative_to(Path("/input")) or out == pdf or report_path in {index_path, pdf, out}:
            raise ValueError("Source input and index are protected; output must be a separate /app/work file")
        index = load_json(index_path)
        matches = [row for row in index.get("files", []) if isinstance(row, dict) and ((row.get("input_path") and Path(row["input_path"]).resolve() == pdf) or row.get("path") == args.source)]
        if len(matches) != 1:
            raise ValueError(f"Expected one indexed source match, got {len(matches)}; bind the actual selected source path")
        record = matches[0]
        digest = sha256_file(pdf)
        if digest != record.get("sha256"):
            raise ValueError("Current PDF hash differs from its source-index record")
        report["source_sha256"] = digest
        if not 1 <= args.page <= int(record.get("page_count", 0)):
            raise ValueError("Requested physical PDF page is outside the actual indexed page range")
        pdfinfo, rasterizer = shutil.which("pdfinfo"), shutil.which("pdftoppm")
        if not pdfinfo or not rasterizer:
            raise RuntimeError("Actual source-page preview requires pdfinfo and pdftoppm")
        info = subprocess.run([pdfinfo, str(pdf)], capture_output=True, text=True, timeout=60, check=False)
        match = re.search(r"^Pages:\s*(\d+)\s*$", info.stdout, re.MULTILINE)
        if info.returncode != 0 or not match or int(match.group(1)) != int(record.get("page_count", 0)):
            raise RuntimeError("pdfinfo failed or disagrees with indexed physical page count")
        out.parent.mkdir(parents=True, exist_ok=True)
        process = subprocess.run([rasterizer, "-f", str(args.page), "-l", str(args.page), "-singlefile", "-r", str(args.dpi), "-png", str(pdf), str(out.with_suffix(""))], capture_output=True, text=True, timeout=180, check=False)
        report["poppler"] = {"return_code": process.returncode, "stderr": process.stderr.strip()[:1000]}
        if process.returncode != 0 or not out.is_file():
            raise RuntimeError("pdftoppm did not produce the selected current PDF page PNG")
        image_sha = sha256_file(out)
        report.update(output_image_sha256=image_sha, ok=True, physical_page_count=int(match.group(1)))
    except Exception as exc:
        report["issues"].append({"code": "source_preview_failed", "message": f"{type(exc).__name__}: {exc}"[:1200]})
    dump_json(report_path, report)
    print(json.dumps({"ok": report["ok"], "out": str(report_path), "image": str(out), "source_sha256": report["source_sha256"], "issues": report["issues"]}, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
