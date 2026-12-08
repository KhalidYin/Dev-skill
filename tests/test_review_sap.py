import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "review-sap"
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _load(name):
    spec = importlib.util.spec_from_file_location(f"review_sap_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


BUILDER = _load("build_issue_log")
ANNOTATE = _load("annotate_docx")
CHECKLIST = BUILDER.load_checklist()

REVIEW = {
    "review_id": "RV-001", "title": "Test review", "sap_document_id": "DOC-01",
    "review_date": "2026-11-03", "reviewer": "AI-assisted draft", "design_tags": ["rct"],
    "dimensions_in_scope": ["STR", "INT", "PRO", "PRG"],
    "checklist_version": "1.0.0", "language": "en",
}
SAP_DOC = {"document_id": "DOC-01", "role": "sap", "title": "SAP", "version": "1.0"}
PROTOCOL_DOC = {"document_id": "DOC-02", "role": "protocol", "title": "Protocol", "version": "2.0"}
FINDING = {
    "finding_id": "F-001", "dimension": "PRO", "checklist_items": ["PRO-05", "INT-03"],
    "type": "inconsistency", "severity": "Critical", "sap_locator": "Sec 8.1",
    "sap_excerpt": "400 participants (200 per arm) will be randomized.",
    "comparator_source": "DOC-02", "comparator_locator": "Sec 10.1",
    "comparator_excerpt": "approximately 420 participants (210 per arm)",
    "issue": "Sample size differs.", "recommendation": "Align with Protocol.",
    "rationale": "Primary analysis power.", "confidence": "high", "verification": "self",
}


class ReviewSapBuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"

    def add(self, record_type, value):
        return BUILDER.append_record(self.run_dir, record_type,
                                     json.dumps(value, ensure_ascii=False), CHECKLIST)

    def stage_valid_set(self, with_protocol=True, finding=True, review=REVIEW, finding_record=FINDING):
        self.add("review", review)
        self.add("document", SAP_DOC)
        roles = {"sap"}
        if with_protocol:
            self.add("document", PROTOCOL_DOC)
            roles.add("protocol")
        if finding:
            self.add("finding", finding_record)
        for item in BUILDER.applicable_items(CHECKLIST, review):
            linked = finding and item["id"] in finding_record["checklist_items"]
            if linked:
                rec = {"item_id": item["id"], "status": "finding",
                       "finding_ids": ["F-001"], "note": "See F-001"}
            elif set(item["requires"]) <= roles:
                rec = {"item_id": item["id"], "status": "pass", "note": "Sec 1 confirmed"}
            else:
                rec = {"item_id": item["id"], "status": "not-assessable",
                       "note": "Missing input"}
            self.add("coverage", rec)

    def check(self):
        return BUILDER.check_records(BUILDER.read_staged(self.run_dir), CHECKLIST)[0]

    def staged_text(self):
        path = BUILDER.staging_path(self.run_dir)
        return path.read_text(encoding="utf-8") if path.exists() else ""

    # --- record-level validation -------------------------------------------

    def test_invalid_json_does_not_touch_staging(self):
        self.add("review", REVIEW)
        before = self.staged_text()
        with self.assertRaises(BUILDER.RecordError):
            BUILDER.append_record(self.run_dir, "document", "{not json", CHECKLIST)
        self.assertEqual(before, self.staged_text())

    def test_unknown_field_rejected(self):
        with self.assertRaises(BUILDER.RecordError):
            self.add("document", {**SAP_DOC, "query_id": "x"})

    def test_pro_finding_requires_comparator_evidence(self):
        bad = {**FINDING, "comparator_excerpt": ""}
        with self.assertRaisesRegex(BUILDER.RecordError, "comparator"):
            self.add("finding", bad)

    def test_low_confidence_cannot_be_critical(self):
        with self.assertRaisesRegex(BUILDER.RecordError, "low-confidence"):
            self.add("finding", {**FINDING, "confidence": "low"})

    def test_critical_omission_requires_comparator_at_add_and_check(self):
        omission = {**FINDING, "dimension": "PRG", "type": "omission",
                    "checklist_items": ["PRG-05"], "sap_locator": "Sec 7.1",
                    "sap_excerpt": "Section 7.1 gives no censoring rule.",
                    "comparator_source": "SAP", "comparator_locator": "Sec 3.1",
                    "comparator_excerpt": "Time to death is the primary endpoint."}
        bad = {**omission, "comparator_excerpt": ""}
        with self.assertRaisesRegex(BUILDER.RecordError, "comparator evidence"):
            self.add("finding", bad)

        self.stage_valid_set(finding_record=omission, review={**REVIEW, "design_tags": ["tte"]})
        self.assertEqual([], self.check())
        records = BUILDER.read_staged(self.run_dir)
        next(r for r in records if r["_type"] == "finding").update(bad)
        errors, _ = BUILDER.check_records(records, CHECKLIST)
        self.assertTrue(any("comparator evidence" in e for e in errors))

    def test_suggestion_cannot_be_major(self):
        bad = {**FINDING, "dimension": "STR", "type": "suggestion", "severity": "Major",
               "checklist_items": ["STR-20"]}
        with self.assertRaisesRegex(BUILDER.RecordError, "suggestion"):
            self.add("finding", bad)

    def test_out_of_scope_observation_shape(self):
        ok = {**FINDING, "finding_id": "F-009", "dimension": "MTH", "type": "out-of-scope-observation",
              "severity": "n/a", "checklist_items": [], "comparator_source": "",
              "comparator_locator": "", "comparator_excerpt": ""}
        self.add("finding", ok)
        with self.assertRaises(BUILDER.RecordError):
            self.add("finding", {**ok, "finding_id": "F-010", "severity": "Minor"})

    def test_unknown_checklist_item_rejected(self):
        with self.assertRaisesRegex(BUILDER.RecordError, "not in checklist"):
            self.add("finding", {**FINDING, "checklist_items": ["PRO-99"]})

    def test_checklist_version_must_match(self):
        with self.assertRaisesRegex(BUILDER.RecordError, "checklist_version"):
            self.add("review", {**REVIEW, "checklist_version": "9.9.9"})

    def test_duplicate_ids_and_second_review_rejected(self):
        self.add("review", REVIEW)
        self.add("document", SAP_DOC)
        with self.assertRaisesRegex(BUILDER.RecordError, "Duplicate"):
            self.add("document", SAP_DOC)
        with self.assertRaisesRegex(BUILDER.RecordError, "already staged"):
            self.add("review", {**REVIEW, "review_id": "RV-002"})

    # --- cross-record checks -----------------------------------------------

    def test_valid_set_passes_check(self):
        self.stage_valid_set()
        self.assertEqual([], self.check())

    def test_review_with_only_implied_all_builds(self):
        self.stage_valid_set(finding=False, review={**REVIEW, "design_tags": []})
        self.assertEqual([], self.check())
        self.assertIn("STR-01", self.staged_text())
        self.assertNotIn("STR-EP-01", self.staged_text())
        out = Path(self.tmp.name) / "log.xlsx"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, BUILDER.main(["build", "--run-dir", str(self.run_dir), "--out", str(out)]))

    def test_staged_review_must_use_current_checklist(self):
        self.stage_valid_set()
        records = BUILDER.read_staged(self.run_dir)
        next(r for r in records if r["_type"] == "review")["checklist_version"] = "0.1.0"
        errors, _ = BUILDER.check_records(records, CHECKLIST)
        self.assertTrue(any("review.checklist_version 0.1.0" in e for e in errors))

    def test_missing_coverage_is_reported(self):
        self.add("review", REVIEW)
        self.add("document", SAP_DOC)
        errors = self.check()
        self.assertTrue(any("Missing coverage for applicable item STR-01" in e for e in errors))

    def test_protocol_item_cannot_pass_without_protocol(self):
        self.add("review", REVIEW)
        self.add("document", SAP_DOC)
        for item in BUILDER.applicable_items(CHECKLIST, REVIEW):
            self.add("coverage", {"item_id": item["id"], "status": "pass", "note": "Sec 1"})
        errors = self.check()
        self.assertTrue(any(e.startswith("PRO-02 needs ['protocol']") for e in errors))

    def test_without_protocol_not_assessable_passes(self):
        self.stage_valid_set(with_protocol=False, finding=False)
        self.assertEqual([], self.check())

    def test_finding_must_be_linked_from_coverage(self):
        self.add("review", REVIEW)
        self.add("document", SAP_DOC)
        self.add("document", PROTOCOL_DOC)
        self.add("finding", FINDING)
        for item in BUILDER.applicable_items(CHECKLIST, REVIEW):
            note = {"item_id": item["id"], "status": "pass", "note": "Sec 1"}
            if item["requires"] == ["sap", "crf"] or "tfl_shells" in item["requires"]:
                note = {"item_id": item["id"], "status": "not-assessable", "note": "Missing"}
            self.add("coverage", note)
        errors = self.check()
        self.assertTrue(any("F-001 lists PRO-05" in e for e in errors))
        self.assertTrue(any("F-001 is not referenced" in e for e in errors))

    def test_coverage_cannot_link_finding_for_different_item(self):
        self.stage_valid_set()
        records = BUILDER.read_staged(self.run_dir)
        coverage = next(r for r in records if r.get("item_id") == "PRO-02")
        coverage.update(status="finding", finding_ids=["F-001"])
        errors, _ = BUILDER.check_records(records, CHECKLIST)
        self.assertTrue(any("coverage PRO-02 lists F-001" in e for e in errors))

    # --- workbook -------------------------------------------------------------

    def test_build_writes_expected_workbook_and_refuses_overwrite(self):
        import openpyxl

        self.stage_valid_set()
        out = Path(self.tmp.name) / "log.xlsx"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, BUILDER.main(["build", "--run-dir", str(self.run_dir), "--out", str(out)]))
            self.assertEqual(1, BUILDER.main(["build", "--run-dir", str(self.run_dir), "--out", str(out)]))
        wb = openpyxl.load_workbook(out)
        self.assertEqual(["Read Me", "Summary", "Findings", "Checklist Coverage",
                          "Protocol-SAP Crosswalk", "Documents", "Basis"], wb.sheetnames)
        findings = wb["Findings"]
        self.assertEqual("F-001", findings["A2"].value)
        self.assertEqual("Open", findings["P2"].value)
        self.assertTrue(str(wb["Summary"]["B3"].value).startswith("=COUNTIFS("))
        coverage_ids = [r[0].value for r in wb["Checklist Coverage"].iter_rows(min_row=2)]
        self.assertIn("STR-EP-01", coverage_ids)  # non-applicable items are listed too

    def test_build_refuses_when_check_fails(self):
        self.add("review", REVIEW)
        self.add("document", SAP_DOC)
        out = Path(self.tmp.name) / "log.xlsx"
        with contextlib.redirect_stdout(io.StringIO()):
            rc = BUILDER.main(["build", "--run-dir", str(self.run_dir), "--out", str(out)])
        self.assertEqual(1, rc)
        self.assertFalse(out.exists())

    def test_workbook_preserves_formula_like_inputs_as_text(self):
        import openpyxl

        self.stage_valid_set(review={**REVIEW, "title": "=1+1"},
                             finding_record={**FINDING, "sap_excerpt": "=2+2"})
        out = Path(self.tmp.name) / "log.xlsx"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, BUILDER.main(["build", "--run-dir", str(self.run_dir), "--out", str(out)]))
        wb = openpyxl.load_workbook(out)
        self.assertEqual(("=1+1", "s"), (wb["Read Me"]["A2"].value, wb["Read Me"]["A2"].data_type))
        self.assertEqual(("=2+2", "s"), (wb["Findings"]["G2"].value, wb["Findings"]["G2"].data_type))
        self.assertEqual("f", wb["Summary"]["B3"].data_type)

    # --- docx comments ----------------------------------------------------------

    def _make_sap_docx(self, path):
        import docx

        d = docx.Document()
        d.add_heading("8 Sample Size", level=1)
        d.add_paragraph("8.1 Sample size")
        d.add_paragraph("With 20% dropout, 400 participants (200 per arm) will be randomized.")
        d.save(path)

    def test_annotate_requires_confirmation_and_writes_copy(self):
        import docx

        self.stage_valid_set()
        sap = Path(self.tmp.name) / "sap.docx"
        out = Path(self.tmp.name) / "sap_reviewed.docx"
        self._make_sap_docx(sap)
        original = sap.read_bytes()
        with contextlib.redirect_stdout(io.StringIO()):
            rc = ANNOTATE.main(["--run-dir", str(self.run_dir), "--sap", str(sap), "--out", str(out)])
        self.assertEqual(2, rc)
        self.assertFalse(out.exists())
        with contextlib.redirect_stdout(io.StringIO()):
            rc = ANNOTATE.main(["--run-dir", str(self.run_dir), "--sap", str(sap),
                                "--out", str(out), "--confirmed"])
        self.assertEqual(0, rc)
        self.assertEqual(original, sap.read_bytes())
        comments = list(docx.Document(str(out)).comments)
        self.assertEqual(1, len(comments))
        self.assertEqual("Khalid Yin", comments[0].author)
        self.assertEqual("KY", comments[0].initials)
        self.assertIn(FINDING["issue"], comments[0].text)
        self.assertIn(FINDING["recommendation"], comments[0].text)
        self.assertNotIn("[F-001", comments[0].text)
        self.assertNotIn("AI-assisted", comments[0].text)
        out_struct = Path(self.tmp.name) / "sap_structured.docx"
        with contextlib.redirect_stdout(io.StringIO()):
            rc = ANNOTATE.main(["--run-dir", str(self.run_dir), "--sap", str(sap),
                                "--out", str(out_struct), "--confirmed", "--style", "structured"])
        self.assertEqual(0, rc)
        struct_comments = list(docx.Document(str(out_struct)).comments)
        self.assertIn("[F-001 |", struct_comments[0].text)
        with contextlib.redirect_stdout(io.StringIO()):
            rc = ANNOTATE.main(["--run-dir", str(self.run_dir), "--sap", str(sap),
                                "--out", str(sap), "--confirmed"])
        self.assertEqual(1, rc)

    def test_anchor_fallback_requires_exact_section_number(self):
        import docx

        doc = docx.Document()
        doc.add_heading("8.1.2 Other population", level=2)
        finding = {**FINDING, "sap_excerpt": "No PP definition"}
        self.assertEqual((None, "no-match"), ANNOTATE.find_anchor(doc.paragraphs, finding))
        doc.add_heading("8.1 Analysis populations", level=1)
        paragraph, method = ANNOTATE.find_anchor(doc.paragraphs, finding)
        self.assertEqual(("8.1 Analysis populations", "section-heading"), (paragraph.text, method))

    def test_anchor_disambiguates_repeated_excerpt_in_section_table(self):
        import docx

        doc = docx.Document()
        doc.add_heading("8.0 Synopsis", level=1)
        doc.add_paragraph("Repeated evidence")
        doc.add_heading("8.1 Analysis populations", level=1)
        cell = doc.add_table(rows=1, cols=1).cell(0, 0)
        cell.text = "Repeated evidence"
        doc.add_heading("8.2 Safety", level=1)
        finding = {**FINDING, "sap_excerpt": cell.text}
        paragraph, method = ANNOTATE.find_anchor(ANNOTATE.iter_paragraphs(doc), finding)
        self.assertEqual("excerpt", method)
        self.assertIs(cell.paragraphs[0]._p, paragraph._p)
        cell.add_paragraph(cell.text)
        self.assertEqual((None, "ambiguous-excerpt"),
                         ANNOTATE.find_anchor(ANNOTATE.iter_paragraphs(doc), finding))

    def test_import_bundle_stages_atomically_and_builds(self):
        bundle_path = Path(self.tmp.name) / "bundle.json"
        coverages = []
        for item in BUILDER.applicable_items(CHECKLIST, REVIEW):
            if item["id"] in FINDING["checklist_items"]:
                coverages.append({"item_id": item["id"], "status": "finding",
                                  "finding_ids": ["F-001"], "note": "See F-001"})
            elif item["requires"] == ["sap", "crf"] or "tfl_shells" in item["requires"]:
                coverages.append({"item_id": item["id"], "status": "not-assessable", "note": "Not supplied"})
            else:
                coverages.append({"item_id": item["id"], "status": "pass", "note": "Sec 1"})
        bad = {"review": REVIEW, "documents": [SAP_DOC, {"document_id": "BAD"}]}
        bundle_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = BUILDER.main(["import-bundle", "--run-dir", str(self.run_dir), "--input", str(bundle_path)])
        self.assertEqual(1, rc)
        self.assertFalse((self.run_dir / BUILDER.STAGING_NAME).exists())

        good = {
            "review": REVIEW,
            "documents": [SAP_DOC, PROTOCOL_DOC],
            "findings": [FINDING],
            "coverage": coverages,
        }
        bundle_path.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
        out = Path(self.tmp.name) / "batch.xlsx"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, BUILDER.main(["import-bundle", "--run-dir", str(self.run_dir), "--input", str(bundle_path)]))
            self.assertEqual(0, BUILDER.main(["check", "--run-dir", str(self.run_dir)]))
            self.assertEqual(0, BUILDER.main(["build", "--run-dir", str(self.run_dir), "--out", str(out)]))
        self.assertTrue(out.is_file())

    def test_annotate_timestamps_natural_same_day_and_utc_aligned(self):
        from datetime import datetime, timedelta, timezone
        import zipfile
        import docx
        from lxml import etree

        self.stage_valid_set()
        sap = Path(self.tmp.name) / "sap_ts.docx"
        out = Path(self.tmp.name) / "sap_ts_reviewed.docx"
        self._make_sap_docx(sap)
        tz_plus8 = timezone(timedelta(hours=8))
        now_local = datetime(2026, 12, 8, 13, 5, 0, tzinfo=tz_plus8)
        ANNOTATE.annotate(self.run_dir, sap, out, "Editorial", "Khalid Yin", "KY",
                          now=now_local, seed=11)
        reopened = docx.Document(str(out))
        self.assertEqual(1, len(reopened.comments))
        with zipfile.ZipFile(out, "r") as zf:
            c_root = etree.fromstring(zf.read("word/comments.xml"))
            id_root = etree.fromstring(zf.read("word/commentsIds.xml"))
            ext_root = etree.fromstring(zf.read("word/commentsExtensible.xml"))
        p2d = {
            el.get(f"{{{ANNOTATE.W16CID_NS}}}paraId"): el.get(f"{{{ANNOTATE.W16CID_NS}}}durableId")
            for el in id_root.findall(f"{{{ANNOTATE.W16CID_NS}}}commentId")
        }
        d2u = {
            el.get(f"{{{ANNOTATE.W16CEX_NS}}}durableId"): el.get(f"{{{ANNOTATE.W16CEX_NS}}}dateUtc")
            for el in ext_root.findall(f"{{{ANNOTATE.W16CEX_NS}}}commentExtensible")
        }
        c_el = c_root.find(f"{{{ANNOTATE.W_NS}}}comment")
        w_date = c_el.get(f"{{{ANNOTATE.W_NS}}}date")
        para_id = c_el.find(f"{{{ANNOTATE.W_NS}}}p").get(f"{{{ANNOTATE.W14_NS}}}paraId")
        self.assertEqual(w_date, d2u[p2d[para_id]])
        parsed = datetime.strptime(w_date, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        self.assertGreaterEqual(parsed.astimezone(tz_plus8), datetime(2026, 12, 8, 9, 0, 0, tzinfo=tz_plus8))
        self.assertLessEqual(parsed.astimezone(tz_plus8), now_local)

    def test_focused_mode_imports_builds_and_annotates_without_full_coverage(self):
        import docx
        import openpyxl

        focused_review = {
            **REVIEW,
            "checklist_version": "1.2.0",
            "review_mode": "focused",
            "dimensions_in_scope": ["STR", "INT", "PRO", "PRG", "MTH"],
        }
        bundle = {
            "review": focused_review,
            "documents": [SAP_DOC, PROTOCOL_DOC],
            "findings": [FINDING],
        }
        bundle_path = Path(self.tmp.name) / "focused.json"
        bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
        out = Path(self.tmp.name) / "focused.xlsx"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, BUILDER.main(["import-bundle", "--run-dir", str(self.run_dir), "--input", str(bundle_path)]))
            self.assertEqual(0, BUILDER.main(["check", "--run-dir", str(self.run_dir)]))
            self.assertEqual(1, BUILDER.main(["check", "--run-dir", str(self.run_dir), "--mode", "full"]))
            self.assertEqual(0, BUILDER.main(["build", "--run-dir", str(self.run_dir), "--out", str(out)]))
        wb = openpyxl.load_workbook(out)
        self.assertEqual(["审核概览", "审阅意见"], wb.sheetnames)
        overview_text = "\n".join(str(r[1]) for r in wb["审核概览"].iter_rows(values_only=True))
        self.assertIn("快速审阅（focused）", overview_text)
        self.assertEqual("意见001", wb["审阅意见"]["A2"].value)
        self.assertEqual("严重", wb["审阅意见"]["C2"].value)
        wb.close()

        sap = Path(self.tmp.name) / "sap_focused.docx"
        reviewed = Path(self.tmp.name) / "sap_focused_reviewed.docx"
        self._make_sap_docx(sap)
        with contextlib.redirect_stdout(io.StringIO()):
            rc = ANNOTATE.main(["--run-dir", str(self.run_dir), "--sap", str(sap),
                                "--out", str(reviewed), "--confirmed"])
        self.assertEqual(0, rc)
        self.assertEqual(1, len(docx.Document(str(reviewed)).comments))


class ReviewSapChecklistTests(unittest.TestCase):
    def test_checklist_integrity(self):
        items = CHECKLIST["items"]
        ids = [i["id"] for i in items]
        self.assertEqual(len(ids), len(set(ids)), "duplicate checklist ids")
        basis_ids = {b["id"] for b in CHECKLIST["basis_register"]}
        roles = set(BUILDER.DOC_ROLES)
        for item in items:
            self.assertIn(item["dimension"], BUILDER.DIMENSIONS, item["id"])
            self.assertTrue(item["id"].startswith(item["dimension"] + "-"), item["id"])
            self.assertTrue(set(item["applies_to"]) <= set(CHECKLIST["design_tags"]), item["id"])
            self.assertTrue(set(item["requires"]) <= roles, item["id"])
            self.assertIn("sap", item["requires"], item["id"])
            self.assertIn(item["severity_hint"], BUILDER.SEVERITIES[:-1], item["id"])
            for b in item["basis"]:
                self.assertIn(b["id"], basis_ids, item["id"])

    def test_basis_register_matches_reference_doc(self):
        text = (SKILL / "references" / "checklist-basis.md").read_text(encoding="utf-8")
        for b in CHECKLIST["basis_register"]:
            self.assertIn(f"| {b['id']} |", text)

    def test_answer_key_items_exist(self):
        key = yaml.safe_load((SKILL / "evals" / "files" / "seeded-answer-key.yaml").read_text(encoding="utf-8"))
        known = {i["id"] for i in CHECKLIST["items"]}
        for defect in key["defects"]:
            self.assertTrue(set(defect["expected_items"]) <= known, defect["id"])

    def test_seeded_fixture_differs_from_clean_only_by_defects(self):
        files = SKILL / "evals" / "files"
        clean = (files / "sap-clean.md").read_text(encoding="utf-8")
        seeded = (files / "sap-seeded.md").read_text(encoding="utf-8")
        self.assertIn("400 participants (200 per arm)", seeded)
        self.assertNotIn("400 participants (200 per arm)", clean)
        self.assertIn("Week 16 = Days 92-126", seeded)
        self.assertIn("Sensitivity analysis 2 (tipping point) is added", seeded)  # decoy kept


if __name__ == "__main__":
    unittest.main()
