#!/usr/bin/env python3
"""Measured, source-text-preserving SVG text layout (not OCR or text generation)."""
from __future__ import annotations

import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common import issue, norm_text

try:
    from PIL import ImageFont
    from fontTools.ttLib import TTFont
except ImportError:  # Core model/index validation does not depend on font metrics.
    ImageFont = None
    TTFont = None

TOKEN_RE = re.compile(r"[A-Za-z0-9_+\-./%]+|\s+|.", re.DOTALL)


def styled_family(requested: str, weight: Any = None, style: Any = None) -> str:
    """Resolve a Fontconfig variant for measurement without changing SVG font-family."""
    bold = str(weight or "").lower() in {"bold", "bolder"}
    try:
        bold = bold or int(weight) >= 700
        semibold = 600 <= int(weight) < 700
    except (TypeError, ValueError):
        semibold = False
    italic = str(style or "").lower() in {"italic", "oblique"}
    suffix = ("Bold Italic" if bold and italic else "Bold" if bold else "Italic" if italic else "SemiBold Italic" if semibold and italic else "SemiBold" if semibold else "")
    return ", ".join(str(row).strip().strip("'\"") + (f":style={suffix}" if suffix else "") for row in requested.split(",") if row.strip().strip("'\""))


class NarrowTextBox(ValueError):
    """The requested width is too small even for one glyph; never truncate."""


@dataclass
class Face:
    requested: str
    family: str
    path: str
    font: Any
    size: float
    font_number: int = 0


class TextMetrics:
    """Measure installed fallback faces; retain coverage and substitution records."""
    def __init__(self) -> None:
        self.available = ImageFont is not None and TTFont is not None and shutil.which("fc-match") is not None
        self._cmaps: dict[tuple[str, int], dict[int, Any]] = {}
        self._faces: dict[tuple[str, str, float], Face] = {}
        self.records: dict[tuple[str, str, float, str], dict[str, Any]] = {}
        self.errors: list[dict[str, Any]] = []
        self.warnings: list[dict[str, Any]] = []
        if not self.available:
            self.errors.append(issue("font_metrics_unavailable", "Install Pillow, fontTools and fontconfig (fc-match) to measure text and inspect glyph coverage; no metrics are synthesized"))

    @staticmethod
    def families(requested: str) -> list[str]:
        return [row.strip().strip("'\"") for row in str(requested).split(",") if row.strip().strip("'\"")]

    def _fc_match(self, requested: str) -> tuple[str, str, int] | None:
        try:
            process = subprocess.run(["fc-match", "-f", "%{family}\n%{file}\n%{index}\n", requested], capture_output=True, text=True, encoding="utf-8", errors="strict", timeout=20, check=False)
            if process.returncode != 0:
                self.warnings.append(issue("font_match_failed", f"fc-match could not resolve {requested!r}; stdout/stderr suppressed except return code {process.returncode}"))
                return None
            rows = process.stdout.splitlines()
            if len(rows) < 2 or not Path(rows[1]).is_file():
                return None
            family, path = rows[0].strip(), str(Path(rows[1]).resolve())
            if family.lower().split(",")[0].split(":")[0] not in requested.lower().split(",")[0]:
                self.warnings.append(issue("font_substitution", f"Requested {requested!r}, installed fallback {family!r}", requested=requested, effective=family))
            try:
                font_number = int(rows[2]) if len(rows) > 2 else 0
            except ValueError:
                font_number = 0
            return family, path, font_number
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            self.warnings.append(issue("font_match_failed", f"{type(exc).__name__} while resolving {requested!r}"))
            return None

    def face(self, text: str, size: float, requested: str) -> Face | None:
        if not self.available or not re.fullmatch(r"[A-Za-z0-9 ,.:'_+/-]+", requested or ""):
            if not requested:
                self.errors.append(issue("font_family_empty", "A concrete font-family request is required"))
            return None
        size = float(size)
        if not 8 <= size <= 64:
            self.errors.append(issue("font_size_out_of_range", f"Text size {size:g} is outside the bounded 8–64 px layout range"))
            return None
        candidates = self.families(requested)
        first = None
        first_missing: list[str] = []
        for candidate in candidates:
            key = (text, candidate, size)
            if key in self._faces:
                face = self._faces[key]
            else:
                match = self._fc_match(candidate)
                if match is None:
                    continue
                family, path, font_number = match
                try:
                    font = ImageFont.truetype(path, max(8, round(size)), index=font_number)
                    face = Face(candidate, family, path, font, size, font_number)
                except Exception as exc:
                    self.warnings.append(issue("font_load_failed", f"Could not load matched font for {candidate!r}: {type(exc).__name__}"))
                    continue
                self._faces[key] = face
            missing = self._missing_glyphs(text, face)
            if first is None:
                first = face
                first_missing = missing
            audit_key = (text, candidate, size, face.path)
            if audit_key not in self.records:
                self.records[audit_key] = {"requested_family": requested, "candidate_family": candidate, "effective_family": face.family, "font_file": face.path, "font_size_px": size, "missing_glyphs": missing, "measurement": "Pillow font.getlength/getbbox(anchor=ls) after fc-match", "renderer_note": "Backend metrics can differ; current rendered PNG/PDF still require actual review"}
            if not missing:
                return face
        if first is None and self.available:
            self.errors.append(issue("font_unresolved", f"No usable font resolved for {requested!r}"))
        elif first is not None and first_missing:
            error = issue("glyph_coverage_missing", f"No fallback face fully covers {text[:120]!r}; missing {first_missing[:12]!r}", requested=requested, missing=first_missing[:24])
            if error not in self.errors:
                self.errors.append(error)
        return first

    def _missing_glyphs(self, text: str, face: Face) -> list[str]:
        try:
            key = (face.path, face.font_number)
            if key not in self._cmaps:
                reader = TTFont(face.path, fontNumber=face.font_number, lazy=True)
                try:
                    self._cmaps[key] = reader.getBestCmap() or {}
                finally:
                    reader.close()
            cmap = self._cmaps[key]
        except Exception:
            return ["glyph-coverage-table-unreadable"]
        return sorted({char for char in text if not char.isspace() and ord(char) not in cmap})

    def width(self, text: str, size: float, requested: str) -> float:
        face = self.face(text, size, requested)
        if face is None:
            # Do not make up an observed metric. This bounded fallback is marked as
            # an unmeasured warning and cannot be used to claim actual text fitting.
            width = sum(1.0 if ord(char) < 128 else 1.75 for char in text) * float(size) * 0.55
            self.warnings.append(issue("font_metrics_unverified", f"No font metrics available for {text[:80]!r}; layout remains candidate-only"))
            return width
        return float(face.font.getlength(text))

    def wrap(self, value: str, max_width: float, size: float, requested: str) -> list[str]:
        """Wrap without deleting or inserting characters; spaces remain in tspan text."""
        text = norm_text(str(value))
        if len(text) > 4096:
            raise ValueError("Text exceeds the 4096-character bounded SVG-label limit")
        if max_width <= 0:
            raise ValueError("Text box width must be positive")
        if not text:
            return [""]
        lines: list[str] = []
        current = ""
        for token in TOKEN_RE.findall(text):
            while token and self.width(current + token, size, requested) > max_width:
                if current:
                    lines.append(current)
                    current = ""
                    continue
                fit = ""
                for position, char in enumerate(token):
                    if self.width(char, size, requested) > max_width:
                        raise NarrowTextBox(f"Single glyph {char!r} exceeds {max_width:g} px at {size:g} px; enlarge layout instead of truncating")
                    if fit and self.width(fit + char, size, requested) > max_width:
                        break
                    fit += char
                if not fit:
                    raise NarrowTextBox("No source text fits the requested text box")
                lines.append(fit)
                token = token[len(fit):]
            current += token
        if current:
            lines.append(current)
        return lines or [text]

    def bbox(self, lines: list[str], size: float, requested: str, x: float = 0, y: float = 0, anchor: str = "start") -> dict[str, float]:
        """Measured tight bounds without changing SVG content or claiming glyph readability."""
        bboxes = []
        for index, line in enumerate(lines):
            face = self.face(line, size, requested)
            baseline = y + index * size * 1.35
            if face is None:
                width = self.width(line, size, requested)
                factor = 0 if anchor == "start" else -0.5 if anchor == "middle" else -1
                bboxes.append((x + factor * width, baseline - size, x + factor * width + width, baseline + size * 0.25))
                continue
            bbox = face.font.getbbox(line, anchor="ls")
            factor = 0 if anchor == "start" else -0.5 if anchor == "middle" else -1
            advance = float(face.font.getlength(line))
            left = x + factor * advance + float(bbox[0])
            right = x + factor * advance + float(bbox[2])
            bboxes.append((left, baseline + float(bbox[1]), right, baseline + float(bbox[3])))
        if not bboxes:
            return {"x": x, "y": y, "width": 0.0, "height": 0.0}
        x1, y1, x2, y2 = min(row[0] for row in bboxes), min(row[1] for row in bboxes), max(row[2] for row in bboxes), max(row[3] for row in bboxes)
        return {"x": x1 - 1, "y": y1 - 1, "width": max(0.0, x2 - x1) + 2, "height": max(0.0, y2 - y1) + 2}

    def add_to(self, parent: Any, element: Any, x: float, y: float, lines: list[str], anchor: str, family: str) -> None:
        size = float(element.get("font-size", "16"))
        bbox = self.bbox(lines, size, family, x, y, anchor)
        for key, value in bbox.items():
            element.set(f"data-bbox-{key}", f"{value:g}")
        element.set("data-font-metrics", "installed-font" if self.available else "unverified")
        if any(char for line in lines for char in line if unicodedata.bidirectional(char) in {"R", "AL"} or unicodedata.combining(char)):
            self.warnings.append(issue("complex_script_or_combining_text", "Actual PDF/PNG visual inspection is required for combining marks or right-to-left text"))

    def audit(self) -> dict[str, Any]:
        return {"schema_version": "apparatus-text-metrics/v1", "available": self.available, "faces": list(self.records.values()), "errors": self.errors, "warnings": self.warnings, "ok": self.available and not self.errors}
