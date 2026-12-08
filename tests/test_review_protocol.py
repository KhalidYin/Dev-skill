import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1] / "review-protocol"
SCRIPT = ROOT / "scripts" / "build_issue_log.py"
SPEC = importlib.util.spec_from_file_location("protocol_issue_log", SCRIPT)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
CHECKLIST = yaml.safe_load(builder.CHECKLIST.read_text(encoding="utf-8"))


def unit(unit_id, scope, title, purpose, comparison, structure, inference, locator, *tags):
    return dict(
        id=unit_id, scope=scope, title=title, purpose=purpose, comparison=comparison,
        structure=structure, inference=inference, locator=locator, tags=list(tags),
        uncertain_tags=[], scope_note="Synthetic protocol excerpt",
    )


RCT = unit("R", "whole", "Randomized", "Comparative efficacy", "Randomized placebo control",
           "Parallel", "Assigned-treatment comparison", "§1, §3 and §10", "randomized", "blinded", "estimand")
SINGLE = unit("S", "whole", "Single-arm", "Response", "Fixed benchmark",
              "Two-stage", "Formal benchmark test", "§1 and §10", "single-arm", "benchmark", "multistage")
SHARED = unit("STUDY", "shared", "Study-wide", "Safety and exploration", "No shared comparison",
              "Multipart", "Shared safety summary", "§1 and §10")
ESC = unit("A", "part", "Part A", "Dose escalation", "Noncomparative cohorts", "Sequential cohorts",
           "Dose assignment using posterior probability", "§4.1 and Appendix A",
           "dose-escalation", "bayesian", "specialist")
EXP = unit("B", "part", "Part B", "Estimate response", "Noncomparative cohorts", "Two expansion cohorts",
           "Descriptive estimation", "§4.2 and §10", "dose-expansion", "multi-cohort", "single-arm")


def make_bundle(*units):
    bundle = {
        "review": {
            "title": "合成方案审核", "date": "2026-11-04", "protocol_id": "DOC-1",
            "checklist_version": "0.2.1", "input_scope": "excerpt",
            "retrieval_status": "unavailable", "retrieval_note": "Offline fixture",
        },
        "documents": [
            {"id": "DOC-1", "role": "protocol", "title": "Synthetic protocol", "version": "1.0",
             "date": "unknown", "location": "fixture.md"},
        ],
        "units": copy.deepcopy(list(units)),
        "sources": [],
        "crosswalk": [
            {"unit_id": u["id"], "parameter": "Inference", "value": u["inference"], "locator": u["locator"],
             "assessment": "observed"} for u in units
        ],
        "findings": [],
        "coverage": [],
        "analyses": [
            {"id": f"AN-{u['id']}", "unit_id": u["id"], "title": u["inference"], "locator": u["locator"],
             "role": "decision" if u["id"] == "A" else "primary"}
            for u in units if u["scope"] != "shared"
        ],
        "analysis_matrix": [],
    }
    for uid, item, state, _ in get_plan(bundle):
        if state == "review":
            bundle["coverage"].append(dict(unit_id=uid, item_id=item["id"], status="not-assessable",
                                           note="This smoke test checks only the seeded evidence links."))
    _, _, review_units = builder.get_scope(bundle, CHECKLIST)
    _, slots = builder.analysis_plan(bundle, CHECKLIST, review_units)
    for analysis, requirements in slots.items():
        for slot in requirements:
            bundle["analysis_matrix"].append(dict(analysis_id=analysis, slot=slot, status="not-assessable",
                                                  note="Outside the seeded evidence for this smoke test."))
    return bundle


def get_plan(bundle):
    _, docs, units = builder.get_scope(bundle, CHECKLIST)
    return list(builder.plan_checks(units, docs, CHECKLIST))


def add_finding(bundle, uid, item, locators, excerpts, *, kind="inconsistency", severity="Major"):
    finding_id = f"F-{len(bundle['findings']) + 1}"
    row = dict(id=finding_id, unit_id=uid, item_ids=[item], type=kind, severity=severity,
               confidence="high", locator=locators[0], evidence=excerpts[0],
               comment="Confirm the governing rule and reconcile the stated decision.", rationale="Changes the decision.")
    if locators[1]:
        row.update(other_doc_id="DOC-1", other_locator=locators[1], other_evidence=excerpts[1])
    bundle["findings"].append(row)
    target = next(r for r in bundle["coverage"] if (r["unit_id"], r["item_id"]) == (uid, item))
    target.update(status="finding", finding_ids=[finding_id], note="See linked evidence")
    return row


class ReviewProtocolTests(unittest.TestCase):
    def validate(self, bundle):
        _, docs, units = builder.get_scope(bundle, CHECKLIST)
        return builder.validate(bundle, CHECKLIST, docs, units, get_plan(bundle))

    def test_three_design_routes_through_workbook(self):
        cases = [
            ((RCT,), "randomized", ("R", "DAT-02"), ("§3", "§7"),
             ("Results are to reflect the assigned treatment regardless of discontinuation.",
              "Participants who discontinue treatment do not receive any further Score S assessment."),
             {("R", "RND-01"): "review", ("R", "SGL-01"): "not-applicable"}),
            ((SINGLE,), "single-arm", ("S", "SEQ-01"), ("§1", "§10"),
             ("Enrollment continues to Stage 2 if at least four responses are observed.",
              "Enrollment continues to a total of 30 if at least three responses are observed"),
             {("S", "BMK-01"): "review", ("S", "RND-01"): "not-applicable", ("S", "EXT-01"): "not-applicable"}),
            ((SHARED, ESC, EXP), "escalation-expansion", ("A", "ESC-01"), ("§4.1", "§7"),
             ("Dose-limiting toxicity (DLT) is evaluated through Day 28",
              "Part A DLT surveillance stops after the Day 21 visit."),
             {("A", "BAY-01"): "review", ("A", "EXP-01"): "not-applicable",
              ("B", "ESC-01"): "not-applicable", ("B", "EXP-01"): "review", ("B", "BMK-01"): "not-applicable"}),
        ]
        for units, fixture, issue, locators, excerpts, expected_routes in cases:
            with self.subTest(fixture=fixture), tempfile.TemporaryDirectory() as temp:
                source = (ROOT / "evals" / "files" / f"{fixture}.md").read_text(encoding="utf-8")
                for excerpt in excerpts:
                    self.assertIn(excerpt, source)
                bundle = make_bundle(*units)
                add_finding(bundle, *issue, locators, excerpts)
                if fixture == "escalation-expansion":
                    evidence = "The protocol provides no exchangeability assessment."
                    self.assertIn(evidence, source)
                    add_finding(bundle, "A", "SPC-01", ("Appendix A", ""), (evidence, ""),
                                kind="statistician-review", severity="")
                bundle["findings"][0]["comment"] = "=2+2"
                inp, out = Path(temp) / "review.json", Path(temp) / "issues.xlsx"
                inp.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
                for command in ("plan", "check", "build"):
                    args = [sys.executable, str(SCRIPT), command, "--input", str(inp)]
                    if command == "build":
                        args += ["--out", str(out)]
                    process = subprocess.run(args, capture_output=True, text=True, encoding="utf-8")
                    self.assertEqual(process.returncode, 0, process.stderr)
                workbook = load_workbook(out)
                self.assertEqual(workbook.sheetnames, ["Overview", "Comments", "Coverage", "Analysis Matrix"])
                routes = {(uid, item["id"]): state for uid, item, state, _ in get_plan(bundle)}
                for pair, status in expected_routes.items():
                    self.assertEqual(routes[pair], status)
                self.assertEqual(routes[(units[0]["id"], "VER-03")], "not-assessable")
                self.assertIn(excerpts[0], workbook["Comments"]["F2"].value)
                self.assertIn(excerpts[1], workbook["Comments"]["F2"].value)
                self.assertEqual(workbook["Comments"]["D2"].data_type, "s")
                self.assertEqual(workbook["Comments"]["D2"].value, "=2+2")
                self.assertEqual(workbook["Comments"].max_column, 9)
                self.assertIn("chapter", {row[1] for row in workbook["Coverage"].values})
                self.assertIn("f", {row[1].data_type for row in workbook["Overview"]})
                workbook.close()
                before = out.read_bytes()
                retry = subprocess.run(args, capture_output=True)
                self.assertNotEqual(retry.returncode, 0)
                self.assertEqual(out.read_bytes(), before)
                expanded = Path(temp) / "details.xlsx"
                extra = subprocess.run(args[:-1] + [str(expanded), "--details"], capture_output=True)
                self.assertEqual(extra.returncode, 0, extra.stderr)
                workbook = load_workbook(expanded)
                self.assertEqual(workbook.sheetnames[-1], "Traceability")
                workbook.close()

    def test_uncertain_tag_and_absent_sap_are_local(self):
        changed = copy.deepcopy(SINGLE)
        changed["tags"].remove("multistage")
        changed["uncertain_tags"] = ["multistage"]
        bundle = make_bundle(changed)
        route = {item["id"]: (state, reason) for _, item, state, reason in get_plan(bundle)}
        self.assertEqual(route["SEQ-01"], ("not-assessable", "Uncertain design: multistage"))
        self.assertEqual(route["VER-03"], ("not-assessable", "Missing document: sap"))
        self.assertEqual(route["OBJ-01"][0], "review")
        self.validate(bundle)

    def test_blocks_missing_coverage_and_unlinked_finding(self):
        bundle = make_bundle(RCT)
        bundle["coverage"].pop()
        with self.assertRaisesRegex(ValueError, "Missing coverage"):
            self.validate(bundle)
        bundle = make_bundle(RCT)
        finding = add_finding(bundle, "R", "DAT-02", ("§3", "§7"), ("commitment", "schedule"))
        finding["item_ids"].append("DAT-01")
        with self.assertRaisesRegex(ValueError, "missing reverse coverage"):
            self.validate(bundle)

    def test_blocks_bad_critical_evidence_and_precedent_as_basis(self):
        bundle = make_bundle(RCT)
        finding = add_finding(bundle, "R", "DAT-02", ("§3", "§7"), ("commitment", "schedule"),
                              severity="Critical")
        finding["confidence"] = "low"
        with self.assertRaisesRegex(ValueError, "low-confidence Critical"):
            self.validate(bundle)
        finding["confidence"] = "high"
        finding["other_locator"] = "§3"
        with self.assertRaisesRegex(ValueError, "two distinct locators"):
            self.validate(bundle)
        finding["other_locator"] = "§7"
        bundle["sources"] = [dict(id="P-01", kind="public-precedent", title="Example",
                                  url="https://example.org/protocol", status="published", version="1",
                                  region="US", checked_date="2026-11-04", locator="§1",
                                  document_type="protocol", relevance="Comparable", limits="Different population")]
        finding.update(basis_id="P-01", basis_locator="§1")
        with self.assertRaisesRegex(ValueError, "precedent cannot serve"):
            self.validate(bundle)

    def test_all_checklist_references_resolve(self):
        item_ids = set()
        basis_ids = {row["id"] for row in CHECKLIST["basis_register"]}
        tags = set(CHECKLIST["design_tags"])
        for item in CHECKLIST["items"]:
            self.assertNotIn(item["id"], item_ids)
            item_ids.add(item["id"])
            self.assertTrue(set(item["basis"]) <= basis_ids)
            self.assertTrue(set(item.get("any_tags", [])) <= tags)
            self.assertTrue(set(item.get("requires", [])) <= builder.ROLES)

    def test_chapter_and_analysis_link_to_one_comment_and_sap_detail(self):
        bundle = make_bundle(SINGLE)
        finding = add_finding(bundle, "S", "CH-04", ("§1", "§10"), ("at least four", "at least three"))
        finding["analysis_ids"] = ["AN-S"]
        stage = next(row for row in bundle["analysis_matrix"] if row["slot"] == "stage-boundaries")
        stage.update(status="finding", finding_ids=[finding["id"]], note="Different continuation boundaries.")
        method = next(row for row in bundle["analysis_matrix"] if row["slot"] == "method")
        method.update(status="sap-detail", locator="§10", value="Binomial response estimation",
                      note="SAP to specify exact interval implementation.")
        self.validate(bundle)
        del method["locator"]
        with self.assertRaisesRegex(ValueError, "analysis value and locator required"):
            self.validate(bundle)
        method["locator"] = "§10"
        fit = next(row for row in bundle["analysis_matrix"] if row["slot"] == "method-fit")
        fit["status"] = "sap-detail"
        with self.assertRaisesRegex(ValueError, "method fit requires a review conclusion"):
            self.validate(bundle)
        fit["status"] = "not-assessable"
        bundle["analysis_matrix"].remove(stage)
        with self.assertRaisesRegex(ValueError, "Missing analysis matrix.*stage-boundaries"):
            self.validate(bundle)

    def test_ambiguity_and_method_mismatch_require_specific_evidence(self):
        bundle = make_bundle(SINGLE)
        finding = add_finding(bundle, "S", "SGL-01", ("§3", ""), ("response-evaluable", ""),
                              kind="ambiguity")
        with self.assertRaisesRegex(ValueError, "two plausible readings"):
            self.validate(bundle)
        finding.update(reading_a="All treated patients", reading_b="Only patients with a scan")
        self.validate(bundle)
        del finding["rationale"]
        with self.assertRaisesRegex(ValueError, "missing text field rationale"):
            self.validate(bundle)
        finding.update(type="method-mismatch", rationale="The planned method cannot use the available data.")
        with self.assertRaisesRegex(ValueError, "method mismatch needs comparator evidence"):
            self.validate(bundle)
        finding.update(other_doc_id="DOC-1", other_locator="§7", other_evidence="No postbaseline assessment.")
        self.validate(bundle)

    def test_annotate_docx_requires_confirmation_and_uses_sponsor_style(self):
        import docx

        annotate_script = ROOT / "scripts" / "annotate_docx.py"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            bundle = make_bundle(RCT)
            add_finding(bundle, "R", "DAT-02", ("§3.1", "§7"),
                        ("Results reflect assigned treatment.", "No follow-up after stop."))
            inp = folder / "review.json"
            inp.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
            proto = folder / "protocol.docx"
            out = folder / "protocol_reviewed.docx"
            doc = docx.Document()
            doc.add_heading("3.1 Primary Estimand", level=1)
            doc.add_paragraph("Results reflect assigned treatment.")
            doc.save(proto)
            original = proto.read_bytes()

            refused = subprocess.run([sys.executable, str(annotate_script), "--input", str(inp),
                                      "--protocol", str(proto), "--out", str(out)],
                                     capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(refused.returncode, 2)
            self.assertFalse(out.exists())

            ok = subprocess.run([sys.executable, str(annotate_script), "--input", str(inp),
                                 "--protocol", str(proto), "--out", str(out), "--confirmed"],
                                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(ok.returncode, 0, ok.stderr + ok.stdout)
            self.assertEqual(original, proto.read_bytes())
            comments = list(docx.Document(str(out)).comments)
            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0].author, "Khalid Yin")
            self.assertEqual(comments[0].initials, "KY")
            self.assertIn("Confirm the governing rule", comments[0].text)
            self.assertNotIn("[F-1", comments[0].text)

            dup = subprocess.run([sys.executable, str(annotate_script), "--input", str(inp),
                                  "--protocol", str(proto), "--out", str(out), "--confirmed"],
                                 capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(dup.returncode, 0)

    def test_annotate_docx_timestamps_natural_same_day_and_utc_aligned(self):
        from datetime import datetime, timedelta, timezone
        import zipfile
        import docx
        from lxml import etree

        spec = importlib.util.spec_from_file_location("protocol_annotate", ROOT / "scripts" / "annotate_docx.py")
        annotator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(annotator)

        tz_plus8 = timezone(timedelta(hours=8))
        now_midday = datetime(2026, 12, 8, 11, 25, 40, tzinfo=tz_plus8)
        stamps = annotator.generate_review_timestamps(4, now=now_midday, seed=42)
        self.assertEqual(len(stamps), 4)
        self.assertEqual(len(set(stamps)), 4)
        self.assertEqual(stamps, sorted(stamps))
        start_expected = datetime(2026, 12, 8, 9, 0, 0, tzinfo=tz_plus8)
        for ts in stamps:
            ts_local = ts.astimezone(tz_plus8)
            self.assertEqual(ts_local.date(), now_midday.date())
            self.assertGreaterEqual(ts_local, start_expected)
            self.assertLessEqual(ts_local, now_midday)

        early_now = datetime(2026, 12, 8, 8, 15, 0, tzinfo=tz_plus8)
        early_stamps = annotator.generate_review_timestamps(3, now=early_now, seed=7)
        for ts in early_stamps:
            self.assertLessEqual(ts, early_now)

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            bundle = make_bundle(RCT)
            add_finding(bundle, "R", "DAT-02", ("§3.1", "§7"),
                        ("Results reflect assigned treatment.", "No follow-up after stop."))
            add_finding(bundle, "R", "N-02", ("§10.1", "§1"),
                        ("Total sample size is 120.", "Synopsis states 100."))
            inp = folder / "review.json"
            inp.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
            proto = folder / "protocol.docx"
            out = folder / "protocol_reviewed.docx"
            doc = docx.Document()
            doc.add_heading("3.1 Primary Estimand", level=1)
            doc.add_paragraph("Results reflect assigned treatment.")
            doc.add_heading("10.1 Sample Size", level=1)
            doc.add_paragraph("Total sample size is 120.")
            doc.save(proto)

            annotator.annotate(inp, proto, out, "all", "Khalid Yin", "KY",
                               now=now_midday, seed=123)
            reopened = docx.Document(str(out))
            self.assertEqual(len(reopened.comments), 2)
            with zipfile.ZipFile(out, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("word/commentsIds.xml", names)
                self.assertIn("word/commentsExtensible.xml", names)
                c_root = etree.fromstring(zf.read("word/comments.xml"))
                id_root = etree.fromstring(zf.read("word/commentsIds.xml"))
                ext_root = etree.fromstring(zf.read("word/commentsExtensible.xml"))
                ct_text = zf.read("[Content_Types].xml").decode("utf-8")
                rels_text = zf.read("word/_rels/document.xml.rels").decode("utf-8")
                self.assertIn("/word/commentsIds.xml", ct_text)
                self.assertIn("/word/commentsExtensible.xml", ct_text)
                self.assertIn("commentsIds.xml", rels_text)
                self.assertIn("commentsExtensible.xml", rels_text)

            w_dates = []
            p2d = {
                el.get(f"{{{annotator.W16CID_NS}}}paraId"): el.get(f"{{{annotator.W16CID_NS}}}durableId")
                for el in id_root.findall(f"{{{annotator.W16CID_NS}}}commentId")
            }
            d2u = {
                el.get(f"{{{annotator.W16CEX_NS}}}durableId"): el.get(f"{{{annotator.W16CEX_NS}}}dateUtc")
                for el in ext_root.findall(f"{{{annotator.W16CEX_NS}}}commentExtensible")
            }
            for c_el in c_root.findall(f"{{{annotator.W_NS}}}comment"):
                w_date = c_el.get(f"{{{annotator.W_NS}}}date")
                para_id = c_el.find(f"{{{annotator.W_NS}}}p").get(f"{{{annotator.W14_NS}}}paraId")
                durable_id = p2d[para_id]
                self.assertEqual(w_date, d2u[durable_id])
                parsed = datetime.strptime(w_date, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                self.assertLessEqual(parsed, now_midday.astimezone(timezone.utc))
                w_dates.append(w_date)
            self.assertEqual(len(set(w_dates)), 2)
            self.assertEqual(w_dates, sorted(w_dates))

    def test_focused_mode_builds_two_sheet_workbook_and_annotates_without_full_coverage(self):
        import docx

        annotate_script = ROOT / "scripts" / "annotate_docx.py"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            minimal = {
                "review": {
                    "title": "快速方案审阅测试", "date": "2026-12-08", "protocol_id": "DOC-1",
                    "checklist_version": CHECKLIST["checklist_version"], "input_scope": "full",
                    "retrieval_status": "unavailable", "retrieval_note": "Offline quick review",
                    "review_mode": "focused",
                },
                "documents": [
                    {"id": "DOC-1", "role": "protocol", "title": "Protocol", "version": "1.0",
                     "date": "2026-12-01", "location": "protocol.docx"},
                ],
                "units": [copy.deepcopy(RCT)],
                "findings": [{
                    "id": "F-1", "unit_id": "R", "item_ids": ["N-02"], "type": "inconsistency",
                    "severity": "Major", "confidence": "high",
                    "locator": "§10.1", "evidence": "Total sample size is 120.",
                    "other_doc_id": "DOC-1", "other_locator": "§1", "other_evidence": "Synopsis states 100.",
                    "comment": "请核对并统一摘要与统计章节的总样本量。", "rationale": "两处样本量不一致影响随机化与检验把握度。",
                }],
            }
            inp, out = folder / "focused.json", folder / "focused.xlsx"
            inp.write_text(json.dumps(minimal, ensure_ascii=False), encoding="utf-8")
            for cmd in ("check", "build"):
                args = [sys.executable, "-X", "utf8", str(SCRIPT), cmd, "--input", str(inp)]
                if cmd == "build":
                    args += ["--out", str(out)]
                proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            wb = load_workbook(out)
            self.assertEqual(wb.sheetnames, ["审核概览", "审阅意见"])
            overview_text = "\n".join(str(r[1]) for r in wb["审核概览"].iter_rows(values_only=True))
            self.assertIn("快速审阅（focused）", overview_text)
            self.assertEqual(wb["审阅意见"]["A2"].value, "意见001")
            self.assertEqual(wb["审阅意见"]["B2"].value, "主要")
            wb.close()

            # Conflicting CLI --mode must fail
            bad_mode = subprocess.run([sys.executable, str(SCRIPT), "check", "--input", str(inp), "--mode", "full"],
                                      capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(bad_mode.returncode, 0)

            # Finding-level comparator rule still strictly enforced in focused mode
            bad_finding = copy.deepcopy(minimal)
            del bad_finding["findings"][0]["other_doc_id"]
            del bad_finding["findings"][0]["other_locator"]
            del bad_finding["findings"][0]["other_evidence"]
            with self.assertRaisesRegex(ValueError, "comparator"):
                self.validate(bad_finding)

            # Word annotation works seamlessly with focused bundle
            proto = folder / "protocol.docx"
            reviewed = folder / "protocol_reviewed.docx"
            doc = docx.Document()
            doc.add_heading("10.1 Sample Size", level=1)
            doc.add_paragraph("Total sample size is 120.")
            doc.save(proto)
            ann = subprocess.run([sys.executable, "-X", "utf8", str(annotate_script),
                                  "--input", str(inp), "--protocol", str(proto),
                                  "--out", str(reviewed), "--confirmed"],
                                 capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(ann.returncode, 0, ann.stderr + ann.stdout)
            self.assertEqual(len(docx.Document(str(reviewed)).comments), 1)


if __name__ == "__main__":
    unittest.main()
