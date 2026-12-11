#!/usr/bin/env python3
"""Export real PNG/PDF artifacts with hash-bound caching and strict checks."""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import struct
import subprocess
import tempfile
import zlib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from common import dump_json, issue, json_sha256, load_json, sha256_file, utc_now

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DPI = 300
EXPECTED_PPM = round(DPI / 0.0254)
HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def svg_dimensions(path: Path) -> tuple[float, float]:
    root = ET.parse(path).getroot()
    dimensions = []
    for attribute in ("width", "height"):
        match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*", root.get(attribute, ""))
        if not match:
            raise ValueError("SVG numeric CSS-pixel width/height are required for 300-dpi export")
        value = float(match.group(1))
        if value <= 0:
            raise ValueError("SVG width/height must be positive")
        dimensions.append(value)
    return dimensions[0], dimensions[1]


def svg_font_families(path: Path) -> list[str]:
    families: list[str] = []
    for element in ET.parse(path).getroot().iter():
        raw = element.get("font-family", "")
        for family in raw.split(","):
            family = family.strip().strip("'\"").strip()
            if family and family not in families:
                families.append(family)
    return families


def set_png_dpi(path: Path, dpi: int = DPI) -> None:
    """Replace pHYs without repairing or otherwise changing rendered pixels."""
    data = path.read_bytes()
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("Not a PNG file")
    ppm = round(dpi / 0.0254)
    payload = struct.pack(">IIB", ppm, ppm, 1)
    chunk = struct.pack(">I", len(payload)) + b"pHYs" + payload + struct.pack(">I", zlib.crc32(b"pHYs" + payload) & 0xFFFFFFFF)
    output = bytearray(PNG_SIGNATURE)
    offset = len(PNG_SIGNATURE)
    inserted = False
    saw_end = False
    while offset < len(data):
        if offset + 12 > len(data):
            raise ValueError("Truncated PNG chunk header")
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        if length > 0x7FFFFFFF or offset + 12 + length > len(data):
            raise ValueError("Truncated or oversized PNG chunk")
        kind = data[offset + 4:offset + 8]
        whole = data[offset:offset + 12 + length]
        offset += 12 + length
        if kind == b"pHYs":
            continue
        output.extend(whole)
        if kind == b"IHDR" and not inserted:
            output.extend(chunk)
            inserted = True
        if kind == b"IEND":
            saw_end = True
            if offset != len(data):
                raise ValueError("Data follows PNG IEND")
            break
    if not inserted or not saw_end:
        raise ValueError("PNG requires IHDR and IEND")
    path.write_bytes(bytes(output))


def png_info(path: Path, expected_dimensions: tuple[int, int] | None = None) -> dict[str, Any]:
    """Validate complete chunk structure, CRCs, zlib data, filters, size and dpi."""
    result: dict[str, Any] = {
        "valid_signature": False, "chunk_boundaries_valid": False, "crc_valid": False,
        "zlib_valid": False, "filter_values_valid": False, "valid": False, "errors": [],
        "expected_pixel_dimensions": list(expected_dimensions) if expected_dimensions else None,
        "pixel_dimension_tolerance": 2,
    }
    errors: list[dict[str, str]] = []

    def fail(code: str, message: str) -> None:
        if len(errors) < 30 and not any(row["code"] == code for row in errors):
            errors.append({"code": code, "message": message})

    try:
        data = path.read_bytes()
    except OSError as exc:
        fail("png_unreadable", f"{type(exc).__name__}: {exc}")
        result["errors"] = errors
        return result
    result["valid_signature"] = data.startswith(PNG_SIGNATURE)
    if not result["valid_signature"]:
        fail("png_signature", "PNG signature is invalid")
        result["errors"] = errors
        return result

    width = height = 0
    bit_depth = color_type = interlace = -1
    idat_parts: list[bytes] = []
    idat_ended = False
    saw_ihdr = saw_iend = False
    boundaries_ok = True
    crc_ok = True
    pPhys: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    chunk_count = 0
    offset = 8
    while offset < len(data):
        if offset + 12 > len(data):
            boundaries_ok = False
            fail("png_truncated_header", "Truncated PNG chunk header")
            break
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        if length > 0x7FFFFFFF or offset + 12 + length > len(data):
            boundaries_ok = False
            fail("png_truncated_chunk", f"Chunk {kind!r} exceeds the remaining file boundary")
            break
        payload = data[offset + 8:offset + 8 + length]
        stored_crc = struct.unpack(">I", data[offset + 8 + length:offset + 12 + length])[0]
        actual_crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
        chunk_count += 1
        chunk_crc_ok = stored_crc == actual_crc
        crc_ok = crc_ok and chunk_crc_ok
        if not chunk_crc_ok:
            fail("png_crc", f"CRC mismatch in chunk {kind.decode('latin1', 'replace')}")
        if len(chunks) < 64:
            chunks.append({"type": kind.decode("latin1", "replace"), "length": length, "crc_ok": chunk_crc_ok})
        if not saw_ihdr and kind != b"IHDR":
            fail("png_ihdr_order", "IHDR must be the first PNG chunk")
        if idat_parts and kind != b"IDAT":
            idat_ended = True
        if kind == b"IHDR":
            if saw_ihdr or length != 13 or offset != 8:
                fail("png_ihdr", "Exactly one 13-byte IHDR must occur first")
            else:
                width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
                result.update(width_px=width, height_px=height, bit_depth=bit_depth,
                              color_type=color_type, compression_method=compression,
                              filter_method=filtering, interlace_method=interlace)
                if width <= 0 or height <= 0:
                    fail("png_dimensions", "IHDR dimensions must be positive")
                if width <= 1 or height <= 1:
                    fail("png_placeholder_dimensions", "1-pixel-wide/high placeholder previews are not accepted")
                if compression != 0 or filtering != 0:
                    fail("png_compression_filter_method", "Unsupported PNG compression/filter method")
                if interlace != 0:
                    fail("png_interlace", "Only non-interlaced PNG scanlines are validated")
                allowed = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
                if color_type not in allowed or bit_depth not in allowed.get(color_type, set()):
                    fail("png_color_bit_depth", "Invalid IHDR color-type/bit-depth combination")
            saw_ihdr = True
        elif kind == b"pHYs":
            if length == 9:
                x_ppm, y_ppm, unit = struct.unpack(">IIB", payload)
                pPhys.append({"pixels_per_meter": [x_ppm, y_ppm], "unit": unit,
                              "dpi": [round(x_ppm * 0.0254, 3), round(y_ppm * 0.0254, 3)] if unit == 1 else None})
            else:
                fail("png_phys_length", "pHYs payload must be exactly 9 bytes")
        elif kind == b"IDAT":
            if idat_ended:
                fail("png_idat_order", "IDAT chunks must be consecutive")
            if not payload:
                fail("png_idat_empty_chunk", "Empty IDAT chunks do not supply raster content")
            idat_parts.append(payload)
        elif kind == b"IEND":
            if length != 0 or saw_iend:
                fail("png_iend", "IEND must be one empty chunk")
            saw_iend = True
            offset += 12 + length
            if offset != len(data):
                boundaries_ok = False
                fail("png_trailing_data", "Data follows PNG IEND")
            break
        offset += 12 + length

    if not saw_ihdr:
        fail("png_ihdr_missing", "IHDR is missing")
    if not saw_iend:
        fail("png_iend_missing", "IEND is missing")
    if not idat_parts or not any(idat_parts):
        fail("png_idat_missing", "At least one non-empty IDAT payload is required")
    result.update(chunks=chunks, chunk_count=chunk_count, chunks_recorded=len(chunks),
                  chunks_truncated=chunk_count > len(chunks), chunk_boundaries_valid=boundaries_ok,
                  crc_valid=crc_ok, phys=pPhys)
    meter_rows = [row for row in pPhys if row["unit"] == 1]
    if meter_rows:
        x_ppm, y_ppm = meter_rows[0]["pixels_per_meter"]
        result["pixels_per_meter"] = [x_ppm, y_ppm]
        result["unit_is_meter"] = True
        result["dpi"] = meter_rows[0]["dpi"]
        if abs(x_ppm - EXPECTED_PPM) > 1 or abs(y_ppm - EXPECTED_PPM) > 1:
            fail("png_dpi", f"Expected approximately {DPI} dpi ({EXPECTED_PPM} pixels/meter), got {x_ppm}/{y_ppm}")
    else:
        result["unit_is_meter"] = False
        fail("png_phys_missing", "A pHYs chunk with meter units is required")

    if expected_dimensions and width > 0 and height > 0:
        result["within_expected_pixel_tolerance"] = (
            abs(width - expected_dimensions[0]) <= 2 and abs(height - expected_dimensions[1]) <= 2
        )
        if not result["within_expected_pixel_tolerance"]:
            fail("png_expected_dimensions", f"Expected {expected_dimensions} +/-2 pixels, got {(width, height)}")

    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if idat_parts and saw_ihdr and channels and bit_depth > 0 and interlace == 0 and width > 0 and height > 0:
        row_bytes = (width * channels * bit_depth + 7) // 8
        expected_raw_bytes = height * (row_bytes + 1)
        compressed = b"".join(idat_parts)
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(compressed, expected_raw_bytes + 1)
            if len(raw) <= expected_raw_bytes and not decoder.unconsumed_tail and not decoder.eof:
                remaining = expected_raw_bytes + 1 - len(raw)
                if remaining > 0:
                    raw += decoder.flush(remaining)
            result["decompressed_data_bytes"] = len(raw)
            result["expected_decompressed_data_bytes"] = expected_raw_bytes
            result["zlib_valid"] = bool(decoder.eof and not decoder.unused_data and
                                        not decoder.unconsumed_tail and len(raw) == expected_raw_bytes)
            if not result["zlib_valid"]:
                fail("png_zlib", "IDAT is not exactly one complete zlib stream of the expected scanline length")
            elif height:
                filters = [raw[row * (row_bytes + 1)] for row in range(height)]
                result["filter_values_valid"] = all(value <= 4 for value in filters)
                if not result["filter_values_valid"]:
                    fail("png_scanline_filter", "Every non-interlaced scanline filter byte must be in 0..4")
        except (zlib.error, ValueError) as exc:
            fail("png_zlib", f"IDAT zlib decompression failed: {type(exc).__name__}: {exc}")
    result["valid"] = not errors
    result["errors"] = errors
    return result


def pdf_info(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {
        "valid_signature": False, "eoi_present": False, "pdfinfo_exit_code": None,
        "pdffonts_exit_code": None, "font_embedding_status": "missing_font_rows_or_unavailable",
        "all_nonempty_font_rows_embedded": None, "valid": False, "errors": [],
    }
    errors: list[dict[str, str]] = []

    def fail(code: str, message: str) -> None:
        errors.append({"code": code, "message": message})

    data = path.read_bytes()
    result["valid_signature"] = data.startswith(b"%PDF-")
    result["eoi_present"] = data.rstrip().endswith(b"%%EOF")
    if not result["valid_signature"]:
        fail("pdf_signature", "PDF header signature is missing")
    if not result["eoi_present"]:
        fail("pdf_eoi", "PDF end-of-file marker %%EOF is missing at the end")
    executable = shutil.which("pdfinfo")
    if not executable:
        result["pdfinfo_error"] = "Required tool pdfinfo is unavailable in PATH; PDF validity cannot be established"
        fail("pdfinfo_unavailable", result["pdfinfo_error"])
    else:
        try:
            proc = subprocess.run([executable, str(path)], capture_output=True, text=True,
                                  errors="replace", timeout=60, check=False)
            result["pdfinfo_exit_code"] = proc.returncode
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if line.startswith(("Pages:", "Page size:", "PDF version:")):
                        key, value = line.split(":", 1)
                        result[key.lower().replace(" ", "_")] = value.strip()
                try:
                    pages = int(result.get("pages", ""))
                    result["page_count"] = pages
                    result["valid_page_count"] = pages >= 1
                    result["single_page"] = pages == 1
                    if pages < 1:
                        fail("pdf_pages", "PDF must contain at least one page")
                except (TypeError, ValueError):
                    result["valid_page_count"] = False
                    fail("pdf_pages", "pdfinfo returned no valid numeric page count")
            else:
                result["pdfinfo_error"] = proc.stderr.strip()[-2000:]
                fail("pdfinfo_failed", f"pdfinfo exited {proc.returncode}")
        except Exception as exc:
            result["pdfinfo_error"] = f"{type(exc).__name__}: {exc}"[:2000]
            fail("pdfinfo_error", result["pdfinfo_error"])

    fonts = shutil.which("pdffonts")
    font_lines: list[str] = []
    if not fonts:
        result["pdffonts_error"] = "pdffonts is unavailable in PATH; font embedding is unknown"
        result["font_embedding_explanation"] = "No embedding conclusion is available because pdffonts could not run."
    else:
        try:
            proc = subprocess.run([fonts, str(path)], capture_output=True, text=True,
                                  errors="replace", timeout=60, check=False)
            result["pdffonts_exit_code"] = proc.returncode
            lines = proc.stdout.strip().splitlines()
            result["fonts_output"] = [line[:500] for line in lines[:52]]
            if proc.returncode != 0:
                result["pdffonts_error"] = proc.stderr.strip()[-2000:]
                result["font_embedding_explanation"] = "pdffonts failed; no embedding conclusion is claimed."
            else:
                after_separator = False
                for line in lines:
                    if line.startswith("---"):
                        after_separator = True
                        continue
                    if after_separator and line.strip():
                        font_lines.append(line[:1000])
                result["nonempty_font_row_count"] = len(font_lines)
                rows: list[dict[str, Any]] = []
                for line in font_lines[:50]:
                    match = re.search(r"\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$", line)
                    embedded = match.group(1) == "yes" if match else None
                    rows.append({"line": line[:500], "embedded": embedded})
                result["font_rows"] = rows
                if not font_lines:
                    result["font_embedding_status"] = "no_font_resources_detected"
                    result["font_embedding_explanation"] = (
                        "pdffonts returned no font-resource rows. This does NOT establish visual font correctness; "
                        "text may be outlined, rasterized, substituted, or absent."
                    )
                elif any(row["embedded"] is False for row in rows):
                    result["font_embedding_status"] = "unembedded"
                    result["all_nonempty_font_rows_embedded"] = False
                    result["font_embedding_explanation"] = "At least one non-empty pdffonts row reports embedded=no."
                elif all(row["embedded"] is True for row in rows) and len(rows) == len(font_lines):
                    result["font_embedding_status"] = "all_embedded"
                    result["all_nonempty_font_rows_embedded"] = True
                    result["font_embedding_explanation"] = "Every non-empty pdffonts font row reports embedded=yes; this is not a visual-font review."
                else:
                    result["font_embedding_status"] = "missing_font_rows_or_unavailable"
                    result["all_nonempty_font_rows_embedded"] = None
                    result["font_embedding_explanation"] = "One or more font rows are missing or could not be parsed; all-embedded is not claimed."
        except Exception as exc:
            result["pdffonts_error"] = f"{type(exc).__name__}: {exc}"[:2000]
            result["font_embedding_explanation"] = "pdffonts could not be evaluated; no embedding conclusion is claimed."
    result["valid"] = not errors
    result["errors"] = errors
    return result


def run_command(command: list[str], timeout: int = 180) -> dict[str, Any]:
    record: dict[str, Any] = {"command": command, "timeout_s": timeout}
    try:
        proc = subprocess.run(command, capture_output=True, text=True, errors="replace",
                              timeout=timeout, check=False)
        record.update(return_code=proc.returncode, stdout=proc.stdout.strip()[-2000:],
                      stderr=proc.stderr.strip()[-2000:])
    except Exception as exc:
        record.update(return_code=None, error=f"{type(exc).__name__}: {exc}"[:2000])
    return record


def artifact(path: Path, fmt: str, backend: str, svg_hash: str | None = None,
             expected_dimensions: tuple[int, int] | None = None) -> dict[str, Any]:
    exists = path.is_file()
    row: dict[str, Any] = {
        "path": str(path.resolve()), "format": fmt, "backend": backend,
        "exists": exists, "size_bytes": path.stat().st_size if exists else 0,
        "sha256": sha256_file(path) if exists else None,
    }
    if svg_hash is not None:
        row["source_svg_sha256"] = svg_hash
    if fmt in {"png", "pdf"}:
        row["compliant"] = False
        if exists:
            row["checks"] = png_info(path, expected_dimensions) if fmt == "png" else pdf_info(path)
            row["compliant"] = bool(row["checks"].get("valid"))
        else:
            row["checks"] = {"valid": False, "errors": [{"code": "artifact_missing", "message": str(path)}]}
    return row


def requested_artifacts(report: Any, svg: Path, out: Path, svg_hash: str,
                        png_path: Path, pdf_path: Path, want_png: bool, want_pdf: bool,
                        expected_dimensions: tuple[int, int]) -> tuple[list[dict[str, Any]], list[str]]:
    """A cache hit requires report/source/path/hash agreement and fresh validity checks."""
    reasons: list[str] = []
    if not isinstance(report, dict) or report.get("schema_version") != "experimental-apparatus-export/v1":
        return [], ["no_matching_export_report"]
    if report.get("ok") is not True:
        reasons.append("old_report_not_ok")
    if Path(str(report.get("input_svg", ""))).resolve() != svg:
        reasons.append("old_report_svg_path_mismatch")
    if report.get("output_directory") != str(out):
        reasons.append("old_report_output_directory_mismatch")
    if report.get("requested") != {"png_300dpi": want_png, "pdf": want_pdf}:
        reasons.append("old_report_request_mismatch")
    old_hash = report.get("input_svg_sha256") or report.get("current_svg_sha256")
    if old_hash != svg_hash:
        reasons.append("old_report_svg_hash_mismatch")
    expected = ([("png", png_path)] if want_png else []) + ([("pdf", pdf_path)] if want_pdf else [])
    old_rows = report.get("artifacts") if isinstance(report.get("artifacts"), list) else []
    by_format = {row.get("format"): row for row in old_rows if isinstance(row, dict)}
    if len(old_rows) != len(expected) or set(by_format) != {fmt for fmt, _ in expected}:
        reasons.append("old_report_artifact_set_mismatch")
        return [], reasons
    rows: list[dict[str, Any]] = []
    for fmt, path in expected:
        old = by_format.get(fmt, {})
        if Path(str(old.get("path", ""))).resolve() != path.resolve():
            reasons.append(f"{fmt}_path_mismatch")
            continue
        row = artifact(path, fmt, str(old.get("backend", "unknown")), svg_hash,
                       expected_dimensions if fmt == "png" else None)
        if row["sha256"] != old.get("sha256") or not HASH_RE.fullmatch(str(old.get("sha256", ""))):
            reasons.append(f"{fmt}_sha256_mismatch")
        if not row["compliant"] or old.get("compliant") is not True:
            reasons.append(f"{fmt}_fresh_validation_failed")
        if old.get("source_svg_sha256") != svg_hash:
            reasons.append(f"{fmt}_source_svg_hash_mismatch")
        for key in ("source_pdf_sha256", "rendered_from_pdf", "requested_dpi", "source_css_dimensions_px"):
            if key in old:
                row[key] = old[key]
        row["cache_reused"] = True
        rows.append(row)
    png = by_format.get("png")
    pdf = by_format.get("pdf")
    if want_png and isinstance(png, dict) and str(png.get("backend", "")).endswith("+pdftoppm"):
        if not HASH_RE.fullmatch(str(png.get("source_pdf_sha256", ""))):
            reasons.append("png_source_pdf_hash_mismatch")
        if want_pdf and isinstance(pdf, dict) and png.get("source_pdf_sha256") != pdf.get("sha256"):
            reasons.append("png_not_bound_to_current_pdf")
    if reasons:
        return [], list(dict.fromkeys(reasons))
    return rows, []


def copy_companions(args: argparse.Namespace, svg: Path, out: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    copied: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    preflight_ok = True
    editable_svg = out / f"{args.name}.svg"
    if svg != editable_svg:
        shutil.copy2(svg, editable_svg)
    row = artifact(editable_svg, "svg", "source-copy")
    row.update(source_path=str(svg), source_sha256=sha256_file(svg),
               copied_sha256_matches=row["sha256"] == sha256_file(svg))
    copied.append(row)
    preflight_ok = preflight_ok and row["copied_sha256_matches"]
    for argument, raw in (("model", args.model), ("source_index", args.source_index), ("verification", args.verification)):
        if not raw:
            continue
        source = Path(raw).resolve()
        record: dict[str, Any] = {"argument": argument, "source_path": str(source), "source_exists": source.is_file()}
        if source.is_file():
            target = out / source.name
            if source != target:
                shutil.copy2(source, target)
            record.update(artifact(target, "json", "source-copy"))
            record["source_sha256"] = sha256_file(source)
            record["copied_sha256_matches"] = record["sha256"] == record["source_sha256"]
            if not record["copied_sha256_matches"]:
                preflight_ok = False
                warnings.append(issue("companion_copy_hash_mismatch", str(source)))
            if argument == "model":
                try:
                    model_document = load_json(source)
                    model_hash = json_sha256(model_document)
                    svg_hash = ET.parse(svg).getroot().get("data-model-sha256")
                    record["model_file_sha256"] = sha256_file(source)
                    record["canonical_model_sha256"] = model_hash
                    record["svg_model_sha256"] = svg_hash
                    if model_document.get("schema_version") != "experimental-apparatus-route/v1" or svg_hash != model_hash:
                        preflight_ok = False
                        warnings.append(issue("model_svg_binding_mismatch", "Current canonical model is not bound to this SVG; refusing new export", str(source)))
                except Exception as exc:
                    preflight_ok = False
                    warnings.append(issue("model_companion_unreadable", f"{type(exc).__name__}: {exc}"[:1500], str(source)))
            if argument == "source_index" and args.verification:
                record["source_index_file_sha256"] = sha256_file(source)
            if argument == "verification":
                try:
                    verification = load_json(source)
                    record["verification_ok"] = verification.get("ok") is True
                    if not verification.get("ok"):
                        preflight_ok = False
                        warnings.append(issue("verification_refused", "SVG verification contains errors or ok is not true; refusing compliant-export claim", str(source)))
                    current_svg_hash = sha256_file(svg)
                    if (verification.get("schema_version") != "experimental-apparatus-svg-verification/v1"
                        or Path(verification.get("svg", "")).resolve() != svg
                        or verification.get("input_svg_file_sha256") != current_svg_hash):
                        preflight_ok = False
                        warnings.append(issue("verification_svg_binding_mismatch", "Verification must name this input SVG and its current file SHA-256; an ok flag alone is insufficient", str(source)))
                    if args.model:
                        model_path = Path(args.model).resolve()
                        if (Path(verification.get("model", "")).resolve() != model_path
                            or verification.get("input_model_file_sha256") != sha256_file(model_path)
                            or verification.get("canonical_model_sha256") != ET.parse(svg).getroot().get("data-model-sha256")):
                            preflight_ok = False
                            warnings.append(issue("verification_model_binding_mismatch", "Verification was produced for another or changed model", str(source)))
                    if args.source_index:
                        index_path = Path(args.source_index).resolve()
                        if Path(verification.get("source_index", "")).resolve() != index_path or verification.get("source_index_file_sha256") != sha256_file(index_path):
                            preflight_ok = False
                            warnings.append(issue("verification_source_index_binding_mismatch", "Verification did not use the supplied current source index", str(source)))
                except Exception as exc:
                    preflight_ok = False
                    record["authenticity_error"] = f"{type(exc).__name__}: {exc}"[:2000]
                    warnings.append(issue("verification_unreadable", record["authenticity_error"], str(source)))
        else:
            record.update(path=str(out / source.name), exists=False, sha256=None, copied_sha256_matches=False)
            preflight_ok = False
            warnings.append(issue("companion_missing", str(source)))
        copied.append(record)
    return copied, warnings, preflight_ok


def fresh_export(svg: Path, out: Path, svg_hash: str, png_path: Path, pdf_path: Path,
                 want_png: bool, want_pdf: bool, width_px: float, height_px: float,
                 expected_dimensions: tuple[int, int]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    attempts: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    intermediates: list[dict[str, Any]] = []
    for path, wanted in ((png_path, want_png), (pdf_path, want_pdf)):
        if wanted and path.exists():
            if path.is_file():
                path.unlink()  # Exact requested target only: never let partial output survive a retry.
            else:
                raise IsADirectoryError(f"Requested artifact path is not a file: {path}")

    current_pdf: Path | None = None
    current_pdf_hash: str | None = None
    pdf_backend = ""
    png_backend = ""
    cairosvg_module: Any = None
    if importlib.util.find_spec("cairosvg") is not None:
        try:
            import cairosvg
            cairosvg_module = cairosvg
        except Exception as exc:
            attempts.append({"backend": "cairosvg", "target": "pdf", "return_code": None,
                             "error": f"{type(exc).__name__}: {exc}"[:2000]})
            warnings.append(issue("cairosvg_import_failed", f"{type(exc).__name__}: {exc}"[:2000]))
    else:
        warnings.append(issue("cairosvg_unavailable", "Trying LibreOffice and Poppler fallback"))

    with tempfile.TemporaryDirectory(prefix="evidence-schematic-export-") as tmp_raw:
        tmp = Path(tmp_raw)
        if cairosvg_module is not None:
            candidate = tmp / "cairosvg.pdf"
            try:
                cairosvg_module.svg2pdf(url=str(svg), write_to=str(candidate), dpi=DPI)
                attempts.append({"backend": "cairosvg", "target": "pdf", "return_code": 0})
            except Exception as exc:
                attempts.append({"backend": "cairosvg", "target": "pdf", "return_code": None,
                                 "error": f"{type(exc).__name__}: {exc}"[:2000]})
                warnings.append(issue("cairosvg_failed", f"{type(exc).__name__}: {exc}"[:2000]))
            if candidate.is_file():
                checks = pdf_info(candidate)
                attempts[-1]["validation_ok"] = checks["valid"]
                if checks["valid"]:
                    current_pdf, pdf_backend = candidate, "cairosvg"
                else:
                    warnings.append(issue("cairosvg_pdf_invalid", "CairoSVG output failed independent PDF validation",
                                          checks=checks["errors"][:8]))

        if current_pdf is None:
            libreoffice = shutil.which("libreoffice")
            if not libreoffice:
                warnings.append(issue("libreoffice_unavailable", "LibreOffice is unavailable; no PDF rendering fallback can run"))
            else:
                lo_dir = tmp / "libreoffice"
                lo_dir.mkdir()
                record = run_command([libreoffice, "--headless", "--convert-to", "pdf", "--outdir", str(lo_dir), str(svg)])
                record.update(backend="libreoffice", target="pdf")
                candidate = lo_dir / f"{svg.stem}.pdf"
                if record.get("return_code") == 0 and candidate.is_file():
                    checks = pdf_info(candidate)
                    record["validation_ok"] = checks["valid"]
                    if checks["valid"]:
                        current_pdf, pdf_backend = candidate, "libreoffice"
                    else:
                        warnings.append(issue("libreoffice_pdf_invalid", "LibreOffice output failed independent PDF validation",
                                              checks=checks["errors"][:8]))
                else:
                    record["validation_ok"] = False
                    warnings.append(issue("libreoffice_pdf_missing", "LibreOffice did not return code 0 with the expected PDF"))
                attempts.append(record)

        if current_pdf is None:
            warnings.append(issue("pdf_not_produced", "No valid current PDF was rendered from the current SVG"))
        else:
            current_pdf_hash = sha256_file(current_pdf)
            if not want_pdf:
                intermediates.append({"role": "png_raster_source_pdf", "path_at_export": str(current_pdf),
                                      "persistent": False, "requested_artifact": False,
                                      "backend": pdf_backend, "sha256": current_pdf_hash,
                                      "source_svg_sha256": svg_hash})
            if want_pdf:
                shutil.copy2(current_pdf, pdf_path)
                published = artifact(pdf_path, "pdf", pdf_backend, svg_hash)
                if not published["compliant"]:
                    warnings.append(issue("pdf_publish_validation_failed", "Published PDF differs from or fails current validation",
                                          path=str(pdf_path)))
                    pdf_path.unlink(missing_ok=True)

            raster_source_hash = current_pdf_hash
            if want_png:
                raster: Path | None = None
                png_backend = ""
                pdftoppm = shutil.which("pdftoppm")
                if pdftoppm:
                    base = tmp / "figure_300dpi"
                    # LO may round the PDF media box by a fraction of a point.  Poppler's
                    # explicit scaling keeps the CSS-pixel-derived raster within tolerance
                    # without synthesizing pixels or bypassing the current real PDF render.
                    record = run_command([pdftoppm, "-png", "-r", str(DPI),
                                          "-scale-to-x", str(expected_dimensions[0]),
                                          "-scale-to-y", str(expected_dimensions[1]),
                                          "-singlefile", str(current_pdf), str(base)])
                    record.update(backend="pdftoppm", target="png")
                    candidate = base.with_suffix(".png")
                    if record.get("return_code") == 0 and candidate.is_file():
                        try:
                            set_png_dpi(candidate, DPI)
                            checks = png_info(candidate, expected_dimensions)
                            record["validation_ok"] = checks["valid"]
                            if checks["valid"]:
                                raster, png_backend = candidate, f"{pdf_backend}+pdftoppm"
                            else:
                                warnings.append(issue("pdftoppm_png_invalid", "Poppler raster failed independent PNG validation",
                                                      checks=checks["errors"][:8]))
                        except Exception as exc:
                            record["validation_ok"] = False
                            record["error"] = f"{type(exc).__name__}: {exc}"[:2000]
                            warnings.append(issue("pdftoppm_png_invalid", record["error"]))
                    else:
                        record["validation_ok"] = False
                        warnings.append(issue("pdftoppm_png_missing", "pdftoppm did not return code 0 with the expected PNG"))
                    attempts.append(record)
                else:
                    warnings.append(issue("pdftoppm_unavailable", "pdftoppm is unavailable; trying direct CairoSVG PNG as a recorded fallback"))

                if raster is None and cairosvg_module is not None:
                    candidate = tmp / "cairosvg.png"
                    try:
                        cairosvg_module.svg2png(url=str(svg), write_to=str(candidate),
                                                output_width=expected_dimensions[0], output_height=expected_dimensions[1], dpi=DPI)
                        record = {"backend": "cairosvg", "target": "png", "return_code": 0,
                                  "warning": "Direct SVG raster fallback; this PNG was not rasterized from the current PDF"}
                        set_png_dpi(candidate, DPI)
                        checks = png_info(candidate, expected_dimensions)
                        record["validation_ok"] = checks["valid"]
                        if checks["valid"]:
                            raster, png_backend = candidate, "cairosvg"
                        else:
                            warnings.append(issue("cairosvg_png_invalid", "CairoSVG raster failed independent PNG validation",
                                                  checks=checks["errors"][:8]))
                    except Exception as exc:
                        record = {"backend": "cairosvg", "target": "png", "return_code": None,
                                  "error": f"{type(exc).__name__}: {exc}"[:2000]}
                        warnings.append(issue("cairosvg_png_failed", record["error"]))
                    attempts.append(record)
                if raster is not None:
                    shutil.copy2(raster, png_path)
                    published = artifact(png_path, "png", png_backend, svg_hash, expected_dimensions)
                    if not published["compliant"]:
                        warnings.append(issue("png_publish_validation_failed", "Published PNG differs from or fails current validation",
                                              path=str(png_path)))
                        png_path.unlink(missing_ok=True)
                else:
                    warnings.append(issue("png_not_produced", str(png_path)))

    rows: list[dict[str, Any]] = []
    if want_png:
        row = artifact(png_path, "png", png_backend or "unavailable", svg_hash, expected_dimensions)
        row.update(requested_dpi=DPI, source_css_dimensions_px=[width_px, height_px])
        if current_pdf is not None:
            row["rendered_from_pdf_sha256"] = current_pdf_hash if "pdftoppm" in row["backend"] else None
            row["source_pdf_sha256"] = current_pdf_hash if "pdftoppm" in row["backend"] else None
            row["current_export_pdf_sha256"] = current_pdf_hash
        rows.append(row)
    if want_pdf:
        rows.append(artifact(pdf_path, "pdf", pdf_backend or "unavailable", svg_hash))
    return rows, attempts, warnings, intermediates


def execute(args: argparse.Namespace) -> dict[str, Any]:
    svg = Path(args.svg).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    png_path = out / f"{args.name}_300dpi.png"
    pdf_path = out / f"{args.name}.pdf"
    report_path = out / "export_report.json"
    if not svg.is_file():
        raise FileNotFoundError(f"Input SVG does not exist: {svg}")
    svg_hash = sha256_file(svg)
    copied, warnings, preflight_ok = copy_companions(args, svg, out)
    width_px, height_px = svg_dimensions(svg)
    expected_dimensions = (round(width_px * DPI / 96), round(height_px * DPI / 96))
    old_report: Any = None
    cache_reasons: list[str] = []
    if report_path.is_file():
        try:
            old_report = load_json(report_path)
        except Exception as exc:
            cache_reasons = [f"old_report_unreadable:{type(exc).__name__}"]
    else:
        cache_reasons = ["export_report_missing"]
    artifacts: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    intermediates: list[dict[str, Any]] = []
    cache_reused = False
    if preflight_ok:
        cached, reasons = requested_artifacts(old_report, svg, out, svg_hash, png_path, pdf_path,
                                              args.png, args.pdf, expected_dimensions)
        cache_reasons.extend(reasons)
        if cached:
            artifacts, cache_reused = cached, True
        else:
            artifacts, attempts, render_warnings, intermediates = fresh_export(
                svg, out, svg_hash, png_path, pdf_path, args.png, args.pdf,
                width_px, height_px, expected_dimensions)
            warnings.extend(render_warnings)
    else:
        cache_reasons.append("preflight_refused")

    expected_count = int(args.png) + int(args.pdf)
    ok = preflight_ok and len(artifacts) == expected_count and all(row.get("compliant") for row in artifacts)
    families = svg_font_families(svg)
    font_match = shutil.which("fc-match")
    if font_match:
        font_checks = [run_command([font_match, family], timeout=30) for family in families]
        font_report: dict[str, Any] = {"requested_families_from_svg": families, "checks": font_checks}
        if not families:
            font_report["status"] = "no_font_family_attributes_detected"
    else:
        font_report = {"requested_families_from_svg": families, "status": "fc-match unavailable"}
    report = {
        "schema_version": "experimental-apparatus-export/v1", "created_at_utc": utc_now(),
        "input_svg": str(svg), "input_svg_sha256": svg_hash, "current_svg_sha256": svg_hash,
        "output_directory": str(out), "ok": ok,
        "requested": {"png_300dpi": args.png, "pdf": args.pdf},
        "editable_sources_and_companions": copied, "artifacts": artifacts,
        "intermediates_not_requested_artifacts": intermediates,
        "backend_attempts": attempts,
        "cache": {"reused": cache_reused, "evaluation": "hit" if cache_reused else "miss",
                  "miss_reasons": list(dict.fromkeys(cache_reasons)),
                  "independent_validation_performed": True},
        "font_substitution_check": font_report,
        "warnings": warnings,
        "limits": [
            "A cached artifact is reused only after current SVG/report/path/hash checks and independent PDF/PNG revalidation; mtime is not a validity criterion.",
            "no_font_resources_detected means pdffonts returned no font rows, not that visual font selection or glyph appearance is correct.",
            "Automated checks do not replace scientific and visual review",
        ],
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--svg", required=True)
    parser.add_argument("--model")
    parser.add_argument("--source-index")
    parser.add_argument("--verification")
    parser.add_argument("--out", required=True)
    parser.add_argument("--name", default="figure")
    parser.add_argument("--png", action="store_true")
    parser.add_argument("--pdf", action="store_true")
    args = parser.parse_args()
    if not args.png and not args.pdf:
        parser.error("Request at least one of --png or --pdf")
    out = Path(args.out).resolve()
    report_path = out / "export_report.json"
    try:
        report = execute(args)
    except Exception as exc:
        svg = Path(args.svg).resolve()
        svg_hash = sha256_file(svg) if svg.is_file() else None
        message = f"{type(exc).__name__}: {exc}"[:2000]
        report = {
            "schema_version": "experimental-apparatus-export/v1", "created_at_utc": utc_now(),
            "input_svg": str(svg), "input_svg_sha256": svg_hash, "current_svg_sha256": svg_hash,
            "output_directory": str(out), "ok": False,
            "requested": {"png_300dpi": args.png, "pdf": args.pdf},
            "editable_sources_and_companions": [], "artifacts": [],
            "intermediates_not_requested_artifacts": [], "backend_attempts": [],
            "cache": {"reused": False, "evaluation": "miss", "miss_reasons": ["execution_failed"],
                      "independent_validation_performed": False},
            "font_substitution_check": {"status": "not_run"},
            "warnings": [issue("export_failed", message)],
            "limits": ["Export failed; no compliance or visual-review claim is made."],
        }
    dump_json(report_path, report)
    concise_artifacts = [{key: row.get(key) for key in ("path", "format", "backend", "sha256", "compliant")}
                         for row in report.get("artifacts", [])]
    print(json.dumps({"ok": report["ok"], "artifacts": concise_artifacts,
                      "cache": report.get("cache"), "warnings": report.get("warnings"),
                      "report": str(report_path)}, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
