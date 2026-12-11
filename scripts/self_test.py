#!/usr/bin/env python3
"""Disclosed synthetic regression tests; not organizer cases, scores or certificates."""
from __future__ import annotations

import copy
import email.parser
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
EXAMPLE = ROOT / "examples" / "minimal"
BIO = ROOT / "examples" / "biological-interface"
SVG_NS = "http://www.w3.org/2000/svg"


def sha(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class SkillRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="experimental-apparatus-self-test-")
        self.work = Path(self.temp.name)
        self.env = dict(os.environ)
        self.env["PYTHONPATH"] = str(SCRIPTS)
        self.index = self.work / "source_index.json"
        self.run_script("source_index.py", "--input", str(EXAMPLE / "sources.txt"), "--input", str(EXAMPLE / "measurements.csv"), "--out", str(self.index))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_script(self, name: str, *args: str, expect: int = 0) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run([sys.executable, str(SCRIPTS / name), *args], capture_output=True, text=True, env=self.env, timeout=180, check=False)
        if proc.returncode != expect:
            self.fail(f"{name} returned {proc.returncode}, expected {expect}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc

    def write_json(self, raw: object, name: str) -> Path:
        path = self.work / name
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def write_model(self, model: dict, name: str = "model.json") -> Path:
        return self.write_json(model, name)

    def model(self) -> dict:
        return json.loads((EXAMPLE / "model.json").read_text(encoding="utf-8"))

    def render(self, model_path: Path, name: str = "figure") -> tuple[Path, Path]:
        svg, verification = self.work / f"{name}.svg", self.work / f"{name}-verification.json"
        self.run_script("make_schematic.py", str(model_path), "--out", str(svg), "--report", str(self.work / f"{name}-layout.json"), "--source-index", str(self.index))
        self.run_script("verify_svg.py", str(model_path), "--svg", str(svg), "--out", str(verification), "--source-index", str(self.index))
        return svg, verification

    def check_model(self, path: Path, name: str = "model-check.json") -> Path:
        report = self.work / name
        self.run_script("model_check.py", str(path), "--index", str(self.index), "--out", str(report))
        return report

    def edit(self, model_path: Path, svg: Path, name: str = "edited") -> tuple[Path, Path, Path]:
        edited, edited_model, report = self.work / f"{name}.svg", self.work / f"{name}-model.json", self.work / f"{name}-edit.json"
        self.run_script("edit_svg.py", "--svg", str(svg), "--model", str(model_path), "--edits", str(EXAMPLE / "edits.json"), "--out", str(edited), "--model-out", str(edited_model), "--report", str(report))
        return edited, edited_model, report

    def test_apparatus_dates_ports_steps_and_native_chart(self) -> None:
        model_path = self.write_model(self.model())
        checked = self.check_model(model_path)
        checks = json.loads(checked.read_text(encoding="utf-8"))
        self.assertTrue(checks["ok"])
        self.assertEqual((checks["counts"]["ports"], checks["counts"]["numbered_steps"]), (10, 5))
        svg, verified = self.render(model_path)
        report = json.loads(verified.read_text(encoding="utf-8"))
        self.assertTrue(report["ok"], report["errors"])
        root = ET.parse(svg).getroot()
        points = root.findall(f".//{{{SVG_NS}}}circle[@data-role='chart-point']")
        self.assertEqual(len(points), 4)
        self.assertEqual({point.get("data-y-raw") for point in points}, {"1.20", "1.10", "1.18", "1.29"})
        self.assertTrue(all(point.get("data-error-plus-raw") == point.get("data-error-minus-raw") for point in points))
        self.assertTrue(root.get("data-model-sha256"))
        geometry = {row["check"] for row in report["checks"]}
        self.assertIn("measured_geometry_and_text", geometry)
        self.assertIn("source_data_chart_readback", geometry)


    def test_source_hash_and_current_source_mutations(self) -> None:
        model = self.model()
        model["relations"][0]["evidence"][0]["quote"] = "invented unsupported connection"
        proc = self.run_script("model_check.py", self.write_model(model), "--index", str(self.index), expect=1)
        self.assertIn("evidence_quote_not_found", proc.stdout)
        model = self.model()
        model["sources"][1]["sha256"] = "0" * 64
        proc = self.run_script("model_check.py", self.write_model(model), "--index", str(self.index), expect=1)
        self.assertIn("source_hash_mismatch", proc.stdout)
        original = self.model()
        data_file = self.work / "measurements.csv"
        shutil.copy2(EXAMPLE / "measurements.csv", data_file)
        source_file = self.work / "sources.txt"
        shutil.copy2(EXAMPLE / "sources.txt", source_file)
        changed_index = self.work / "mutated-source-index.json"
        self.run_script("source_index.py", "--input", str(source_file), "--input", str(data_file), "--out", str(changed_index))
        data_file.write_text(data_file.read_text(encoding="utf-8").replace("1.20", "1.30"), encoding="utf-8")
        proc = self.run_script("model_check.py", self.write_model(original, "mutated-source-model.json"), "--index", str(changed_index), "--out", str(self.work / "mutated-source-check.json"), expect=1)
        self.assertIn("source_current_hash_mismatch", proc.stdout)
        updated = json.loads(changed_index.read_text(encoding="utf-8"))
        for row in updated["files"]:
            source_path = self.work / row["path"]
            if source_path.suffix == ".csv":
                row["sha256"] = sha(source_path)
        updated["visual_source_review"] = {"note": "Synthetic mutation regression only; no scientific claim"}
        self.work.joinpath("mutated-source-current-index.json").write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
        original["sources"][1]["sha256"] = sha(data_file)
        original["charts"][0]["evidence"][0]["quote"] = original["charts"][0]["evidence"][0]["quote"].replace("1.20", "1.30")
        proc = self.run_script("model_check.py", self.write_model(original, "updated-source-model.json"), "--index", str(self.work / "mutated-source-current-index.json"), "--out", str(self.work / "updated-source-check.json"), expect=1)
        # Manually editing the digest is not source extraction: the original content fingerprint remains bound to the old file.
        self.assertIn("source_index_extraction_hash_mismatch", proc.stdout)
        fresh_index = self.work / "fresh-read-source-index.json"
        self.run_script("source_index.py", "--input", str(source_file), "--input", str(data_file), "--out", str(fresh_index))
        self.run_script("model_check.py", self.write_model(original, "fresh-read-source-model.json"), "--index", str(fresh_index), "--out", str(self.work / "fresh-read-source-check.json"))

    def test_steps_ports_directions_and_unknown_semantics(self) -> None:
        model = self.model()
        model["entities"][1]["step"] = model["entities"][0]["step"]
        proc = self.run_script("model_check.py", self.write_model(model), "--index", str(self.index), expect=1)
        self.assertIn("step_number_duplicate", proc.stdout)
        model = self.model()
        del model["relations"][0]["target_port"]
        proc = self.run_script("model_check.py", self.write_model(model), "--index", str(self.index), expect=1)
        self.assertIn("connection_ports_required", proc.stdout)
        model = self.model()
        model["entities"][1]["ports"][1]["direction"] = "in"
        proc = self.run_script("model_check.py", self.write_model(model), "--index", str(self.index), "--out", str(self.work / "wrong-direction.json"), expect=1)
        self.assertIn("port_direction_mismatch", proc.stdout)
        model = self.model()
        model["entities"][1]["ports"][1]["direction"] = "unknown"
        report = self.work / "unknown-direction.json"
        self.run_script("model_check.py", self.write_model(model), "--index", str(self.index), "--out", str(report))
        self.assertTrue(json.loads(report.read_text(encoding="utf-8"))["completion_blockers"])

    def test_port_endpoint_and_path_tampering_are_refused(self) -> None:
        model_path = self.write_model(self.model())
        svg, _ = self.render(model_path)
        root = ET.parse(svg).getroot()
        node = root.find(f".//{{{SVG_NS}}}g[@data-node-id='FT1']")
        marker = node.find(f"{{{SVG_NS}}}circle[@data-port-id='out']")
        original_cy = marker.get("cy")
        marker.set("cy", str(float(original_cy) + 3))
        ET.ElementTree(root).write(svg, encoding="utf-8", xml_declaration=True)
        proc = self.run_script("verify_svg.py", str(model_path), "--svg", str(svg), "--out", str(self.work / "tampered-port.json"), "--source-index", str(self.index), expect=1)
        self.assertIn("port_alignment_failed", proc.stdout)
        marker.set("cy", original_cy)
        edge = root.find(f".//{{{SVG_NS}}}g[@data-relation-id='F1']")
        geometry = next(row for row in edge if row.get("data-role") == "edge-geometry")
        tokens = geometry.get("d").split()
        self.assertEqual(tokens[0], "M")
        tokens[1] = str(float(tokens[1]) + 2)
        geometry.set("d", " ".join(tokens))
        ET.ElementTree(root).write(svg, encoding="utf-8", xml_declaration=True)
        proc = self.run_script("verify_svg.py", str(model_path), "--svg", str(svg), "--out", str(self.work / "tampered-path.json"), "--source-index", str(self.index), expect=1)
        self.assertTrue("edge_geometry_metadata_mismatch" in proc.stdout or "connection_port_alignment_failed" in proc.stdout, proc.stdout)

    def test_crossing_and_unbounded_label_edits_are_refused(self) -> None:
        model = self.model()
        control = next(row for row in model["relations"] if row["id"] == "D1")
        del control["route"]
        model_path = self.write_model(model)
        self.check_model(model_path, "crossing-model.json")
        svg = self.work / "crossing.svg"
        self.run_script("make_schematic.py", str(model_path), "--out", str(svg), "--report", str(self.work / "crossing-layout.json"), "--source-index", str(self.index))
        proc = self.run_script("verify_svg.py", str(model_path), "--svg", str(svg), "--out", str(self.work / "crossing-report.json"), "--source-index", str(self.index), expect=1)
        self.assertIn("connection_crosses_unrelated_component", proc.stdout)
        model_path = self.write_model(self.model(), "bounded-model.json")
        svg, _ = self.render(model_path, "bounded")
        before = sha(svg)
        edits = {"operations": [{"op": "set_font_size", "target": "P1", "value": 64, "reason": "Negative test for a font change requiring global reflow"}]}
        proc = self.run_script("edit_svg.py", "--svg", str(svg), "--model", str(model_path), "--edits", str(self.write_json(edits, "unsafe-edit.json")), "--out", str(self.work / "refused.svg"), "--model-out", str(self.work / "refused-model.json"), "--report", str(self.work / "refused-edit-report.json"), expect=1)
        self.assertIn("overflow", proc.stdout)
        self.assertFalse((self.work / "refused.svg").exists())
        self.assertEqual(before, sha(svg))

    def test_source_preserving_chinese_edit_and_relation_type_style(self) -> None:
        model_path = self.write_model(self.model())
        original_svg, _ = self.render(model_path, "before-edit")
        before_tree = ET.parse(original_svg).getroot()
        before_charts = ET.tostring(before_tree.find(f".//{{{SVG_NS}}}g[@id='layer-charts']"))
        before_groups = ET.tostring(before_tree.find(f".//{{{SVG_NS}}}g[@id='layer-groups']"))
        edited, edited_model, report = self.edit(model_path, original_svg)
        record = json.loads(report.read_text(encoding="utf-8"))
        self.assertTrue(record["ok"])
        self.assertTrue(record["preserved"]["ok"])
        root = ET.parse(edited).getroot()
        self.assertEqual(ET.tostring(root.find(f".//{{{SVG_NS}}}g[@id='layer-charts']")), before_charts)
        self.assertEqual(ET.tostring(root.find(f".//{{{SVG_NS}}}g[@id='layer-groups']")), before_groups)
        model = json.loads(edited_model.read_text(encoding="utf-8"))
        transports = [row for row in model["relations"] if row["type"] == "transports"]
        self.assertTrue(all(row["style"]["stroke"] == "#c34a36" for row in transports))
        for row in transports:
            path = root.find(f".//{{{SVG_NS}}}g[@data-relation-id='{row['id']}']/*[@data-role='edge-geometry']")
            self.assertEqual(path.get("stroke"), "#c34a36")
        label = root.find(f".//{{{SVG_NS}}}g[@data-node-id='P1']/{{{SVG_NS}}}text[@data-role='node-label']")
        self.assertEqual("".join(row.text or "" for row in label.findall(f"{{{SVG_NS}}}tspan")), "Pump P-01")
        legend = root.find(f".//{{{SVG_NS}}}line[@data-relation-type='transports']")
        self.assertEqual(legend.get("stroke"), "#c34a36")
        self.assertEqual(root.find(f".//{{{SVG_NS}}}marker[@id='arrow-transports']/{{{SVG_NS}}}path").get("fill"), "#c34a36")
        self.check_model(edited_model)
        verification = self.work / "bounded-edit-verification.json"
        self.run_script("verify_svg.py", str(edited_model), "--svg", str(edited), "--out", str(verification), "--source-index", str(self.index))
        self.assertTrue(json.loads(verification.read_text(encoding="utf-8"))["ok"])

    def test_exports_stale_companion_refusal_and_honest_partial(self) -> None:
        model_path = self.write_model(self.model())
        svg, _ = self.render(model_path, "export-original")
        edited, edited_model, edit_report = self.edit(model_path, svg)
        checked = self.check_model(edited_model)
        verified = self.work / "export-bounded-edited-verification.json"
        self.run_script("verify_svg.py", str(edited_model), "--svg", str(edited), "--out", str(verified), "--source-index", str(self.index))
        out = self.work / "output"
        common = ("--model", str(edited_model), "--source-index", str(self.index), "--verification", str(verified), "--out", str(out))
        self.run_script("export_svg.py", "--svg", str(edited), *common, "--png", "--pdf")
        first = json.loads((out / "export_report.json").read_text(encoding="utf-8"))
        self.assertTrue(first["ok"], first["warnings"])
        png = next(row for row in first["artifacts"] if row["format"] == "png")
        self.assertEqual(len(first["artifacts"]), 2)
        self.assertTrue(png["checks"]["unit_is_meter"])
        raw_review = {"schema_version": "experimental-apparatus-visual-review/v1", "reviewer": "agent", "performed": False, "svg_sha256": first["current_svg_sha256"], "artifacts": [{"path": row["path"], "sha256": row["sha256"], "observed": False, "observations": [], "issues": ["Technical-only regression: no artifact was visually observed"]} for row in first["artifacts"]]}
        raw_review_path = self.write_json(raw_review, "not-observed.json")
        review_validation = self.work / "not-observed-validation.json"
        self.run_script("review_figure.py", "--export-report", str(out / "export_report.json"), "--review", str(raw_review_path), "--out", str(review_validation), expect=1)
        self.assertFalse(json.loads(review_validation.read_text(encoding="utf-8"))["ok"])
        self.run_script("init_result.py", "--case", str(EXAMPLE / "case.json"), "--output", str(out))
        arguments = ("--case", str(EXAMPLE / "case.json"), "--result", str(out / "result.json"), "--model", str(edited_model), "--source-index", str(self.index), "--model-check", str(checked), "--verification", str(verified), "--export-report", str(out / "export_report.json"), "--editable-svg", str(edited), "--edit-report", str(edit_report), "--visual-review", str(review_validation))
        self.run_script("finalize_result.py", *arguments, expect=2)
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["export_artifact"]), 2)
        self.assertEqual(sum(len(row["ports"]) for row in result["content_map"]["entities"]), 10)
        result_check = self.work / "partial-result-check.json"
        self.run_script("check_result.py", "--case", str(EXAMPLE / "case.json"), "--result", str(out / "result.json"), "--out", str(result_check), expect=1)
        self.assertFalse(json.loads(result_check.read_text(encoding="utf-8"))["ok"])
        tree = ET.parse(edited)
        tree.getroot().find(f".//{{{SVG_NS}}}text[@id='figure-title']/{{{SVG_NS}}}tspan").text = "Unverified subsequent mutation"
        tree.write(edited, encoding="utf-8", xml_declaration=True)
        original_png_sha = sha(png["path"])
        proc = self.run_script("export_svg.py", "--svg", str(edited), *common, "--png", "--pdf", expect=1)
        self.assertIn("verification_svg_binding_mismatch", proc.stdout)
        self.assertEqual(original_png_sha, sha(png["path"]))
        self.assertFalse(json.loads((out / "export_report.json").read_text(encoding="utf-8"))["ok"])

    def test_biological_regions_membrane_gene_and_feedback_markers(self) -> None:
        index = self.work / "bio-index.json"
        self.run_script("source_index.py", "--input", str(BIO / "sources.txt"), "--out", str(index))
        model_path = self.write_model(json.loads((BIO / "model.json").read_text(encoding="utf-8")), "bio-model.json")
        checked = self.work / "bio-check.json"
        self.run_script("model_check.py", str(model_path), "--index", str(index), "--out", str(checked))
        svg = self.work / "bio.svg"
        self.run_script("make_schematic.py", str(model_path), "--out", str(svg), "--report", str(self.work / "bio-layout.json"), "--source-index", str(index))
        verified = self.work / "bio-verification.json"
        self.run_script("verify_svg.py", str(model_path), "--svg", str(svg), "--out", str(verified), "--source-index", str(index))
        root = ET.parse(svg).getroot()
        reactor = root.find(f".//{{{SVG_NS}}}g[@data-node-id='R']")
        self.assertEqual(reactor.get("data-placement"), "membrane")
        self.assertEqual(len(root.findall(f".//{{{SVG_NS}}}line[@data-role='membrane-line']")), 2)
        gene = root.find(f".//{{{SVG_NS}}}g[@data-node-id='G']/{{{SVG_NS}}}text[@data-role='node-label']")
        self.assertEqual(gene.get("font-style"), "italic")
        for relation_id, marker in (("A1", "arrow-activates"), ("I1", "bar-inhibits")):
            path = root.find(f".//{{{SVG_NS}}}g[@data-relation-id='{relation_id}']/*[@data-role='edge-geometry']")
            self.assertIn(marker, path.get("marker-end", ""))

    def test_source_preview_and_unperformed_observation_are_rejected(self) -> None:
        # A rasterized generic interface artifact is only a tool-input probe, not an organizer source.
        if shutil.which("libreoffice") is None:
            self.skipTest("PDF source probing requires the documented LibreOffice/Poppler fallback")
        model_path = self.write_model(self.model())
        svg, verified = self.render(model_path, "source-probe")
        out = self.work / "probe"
        self.run_script("export_svg.py", "--svg", str(svg), "--model", str(model_path), "--source-index", str(self.index), "--verification", str(verified), "--out", str(out), "--png", "--pdf")
        index = self.work / "pdf-source-index.json"
        self.run_script("source_index.py", "--input", str(out / "figure.pdf"), "--out", str(index))
        index_document = json.loads(index.read_text(encoding="utf-8"))
        self.assertTrue(index_document["files"][0]["page_count"], 1)
        preview = self.write_json({"schema_version": "experimental-apparatus-source-observation/v1", "reviewer": "agent", "performed": False, "source_path": index_document["files"][0]["path"], "source_sha256": index_document["files"][0]["sha256"], "locator": "figure.pdf#page=1", "preview_report": str(self.work / "missing-preview.json"), "preview": {"path": str(out / "figure_300dpi.png"), "sha256": sha(out / "figure_300dpi.png")}, "observations": [], "issues": ["No source-page image was viewed"]}, "source-not-observed.json")
        reviewed = self.work / "source-not-observed-review.json"
        proc = self.run_script("source_review.py", "--index", str(index), "--review", str(preview), "--out", str(reviewed), expect=1)
        self.assertIn("agent_observation_required", proc.stdout)


if __name__ == "__main__":
    result = unittest.main(verbosity=2, exit=False)
    raise SystemExit(0 if result.result.wasSuccessful() else 1)
