"""SAP report ordering, supporting references and legacy compatibility."""
import json
from pathlib import Path
import tempfile
import unittest

from openpyxl import load_workbook

import test_review_crosswalk as crosswalk
import test_review_depth as depth

builder = depth.sap.BUILDER
layout = builder.report_layout


class SapReportTests(unittest.TestCase):
    def staged(self, folder):
        crosswalk.sap_example(folder)
        return builder.read_staged(folder)

    def test_current_cli_integrates_peer_support_and_separates_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = crosswalk.sap_example(Path(tmp))
            wb = load_workbook(output)
            self.assertNotIn("Peer study 对照", wb.sheetnames)
            self.assertEqual(wb.sheetnames[:2], ["审核概览", "审阅意见"])
            opinion = wb["审阅意见"]
            self.assertEqual(opinion["B2"].value, "样本量、期中分析与决策")
            self.assertIn(depth.PEER_URL, opinion["H2"].value)
            self.assertIn("阈值不能移用", opinion["H2"].value)
            self.assertIn("原句与全文对照", opinion["A2"].hyperlink.location)
            ids = [r[0] for r in wb["原句与全文对照"].iter_rows(min_row=2, values_only=True)]
            self.assertFalse(any(i.startswith(("STR-", "INT-", "PRO-", "PRG-", "MTH-", "XW-")) for i in ids))
            self.assertIn("检查项覆盖", wb.sheetnames)
            self.assertIn("参数对照", wb.sheetnames)
            self.assertEqual(opinion["D2"].value, "主要")
            self.assertEqual(opinion["I2"].value, "待处理")
            dropdown, = opinion.data_validations.dataValidation
            self.assertIn("I2", dropdown)
            self.assertEqual(dropdown.formula1, '"待处理,已采纳,未采纳,已解决,已关闭"')
            summary = wb["审核概览"]
            for label in ["严重", "主要", "次要", "编辑性", "不适用", "待处理", "已采纳", "未采纳", "已解决", "已关闭"]:
                cell = next(c for c in summary["A"] if c.value == label)
                column = "D" if label in layout.SEVERITY_LABELS.values() else "I"
                self.assertEqual(summary.cell(cell.row, 2).value,
                                 f"=COUNTIF(审阅意见!{column}:{column},{cell.coordinate})")
            self.assertIn("置信度 · 高", opinion["H2"].value)
            self.assertEqual({r[3] for r in list(wb["检查项覆盖"].values)[1:]}, {"发现问题", "无法评估"})
            self.assertEqual(wb["资料与范围"]["F2"].value, "节选")
            self.assertIn(" · 方案要求\n", wb[crosswalk.rc.PS]["C2"].value)
            self.assertEqual(opinion["A2"].value, "意见001")
            self.assertIn("意见001 · 主要", [cell.value for cell in summary["A"]])
            self.assertIn("内部一致性03", opinion["H2"].value)
            self.assertIn("资料02", opinion["H2"].value)
            self.assertEqual(wb["资料与范围"]["A3"].value, "资料02")
            self.assertTrue(all(i.startswith("原句") for i in ids))
            coverage = list(wb["检查项覆盖"].values)
            self.assertEqual(next(r[5] for r in coverage if r[1] == "内部一致性03"), "意见001")
            panel = wb[crosswalk.rc.PS]
            self.assertEqual(panel["I2"].hyperlink.location, "'审阅意见'!A2")
            self.assertEqual(panel["I2"].value, opinion["A2"].value)
            self.assertTrue(panel["C2"].value.startswith("条目"))
            self.assertIn("分析001", panel["D2"].value)
            wb.close()

    def test_current_review_can_build_without_peer_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            records = [r for r in self.staged(folder) if r["_type"] != "peer"]
            for r in records:
                if r["_type"] == "finding":
                    r.pop("peer_note", None)
            source = folder / builder.STAGING_NAME
            source.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf8")
            depth.run(depth.sap.SCRIPTS / "build_issue_log.py", "check", "--run-dir", folder)
            output = folder / "no-peers.xlsx"
            depth.run(depth.sap.SCRIPTS / "build_issue_log.py", "build", "--run-dir", folder, "--out", output)
            wb = load_workbook(output)
            self.assertIn(depth.SUMMARY, wb["审阅意见"]["H2"].value)
            self.assertNotIn("补充支持 ·", wb["审阅意见"]["H2"].value)
            wb.close()

    def test_report_order_and_links_are_stable_when_staging_order_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = self.staged(Path(tmp))
            errors, grouped = builder.check_records(records, depth.sap.CHECKLIST)
            self.assertEqual(errors, [])
            original = grouped["finding"][0]
            grouped["finding"] = []
            grouped["sentence"] = []
            grouped["peer"] = []
            grouped["comparison"] = []
            # A lower-severity endpoint issue precedes a higher-severity method issue.
            for fid, item, severity, location in [
                ("F-005", "PRG-10", "Critical", "Sec 10"),
                ("F-003", "STR-16", "Major", "Sec 10"),
                ("F-004", "STR-16", "Major", "Sec 2"),
                ("F-002", "STR-16", "Critical", "Sec 20"),
            ]:
                grouped["finding"].append(dict(original, finding_id=fid, checklist_items=[item],
                                                severity=severity, sap_locator=location, sap_excerpt="=1+1"))
                grouped["sentence"].append(dict(depth.example("sap")[1][-1], id="S" + fid,
                                                 finding_ids=[fid], scope="A1", locator=location))
            first, order = layout.build(grouped, depth.sap.CHECKLIST, builder.TRACKING_STATUS)
            self.assertEqual(list(order), ["F-002", "F-004", "F-003", "F-005"])
            grouped["finding"].reverse()
            grouped["sentence"].reverse()
            second, reordered = layout.build(grouped, depth.sap.CHECKLIST, builder.TRACKING_STATUS)
            self.assertEqual(order, reordered)
            self.assertEqual([r[0] for r in list(second["审阅意见"].values)[1:]],
                             ["意见002", "意见004", "意见003", "意见005"])
            self.assertEqual(list(first["审阅意见"].values), list(second["审阅意见"].values))
            for row in second["审阅意见"].iter_rows(min_row=2):
                target = row[0].hyperlink.location.split("!A")[1]
                self.assertEqual(second["原句与全文对照"].cell(int(target), 9).value, row[0].value)
                self.assertIn("=1+1", row[7].value)
                self.assertEqual(row[7].data_type, "s")
            first.close()
            second.close()

    def test_peer_cannot_support_an_unrelated_analysis_topic(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = self.staged(Path(tmp))
            peer = next(r for r in records if r["_type"] == "peer" and r.get("finding_ids"))
            peer["topic"] = "分析集"
            errors, _ = builder.check_records(records, depth.sap.CHECKLIST)
            self.assertTrue(any("matching opinion scope and topic" in e for e in errors))

    def test_checklist_module_map_and_cross_design_coverage(self):
        self.assertEqual(set(layout.ITEM_MODULE), set(depth.sap.CHECKLIST["by_id"]))
        for item in depth.sap.CHECKLIST["items"]:
            self.assertRegex(item["check_zh"], r"[一-龥]", item["id"])
        for labels, codes in [(layout.SEVERITY_LABELS, builder.SEVERITIES),
                              (layout.STATUS_LABELS, builder.TRACKING_STATUS),
                              (layout.COVERAGE_LABELS, builder.COVERAGE_STATUS),
                              (layout.MATCH_LABELS, builder.MATCH_VALUES),
                              (layout.ROLE_LABELS, builder.DOC_ROLES),
                              (layout.DIMENSION_LABELS, builder.DIMENSIONS),
                              (layout.CONFIDENCE_LABELS, builder.CONFIDENCE),
                              (layout.VERIFICATION_LABELS, builder.VERIFICATION),
                              (layout.KIND_LABELS, set.union(*builder.rc.KINDS.values()))]:
            self.assertEqual(set(labels), set(codes))
            self.assertEqual(len(set(labels.values())), len(codes))
        review = dict(depth.sap.REVIEW, checklist_version="1.2.0", design_tags=["tte"],
                      dimensions_in_scope=builder.DIMENSIONS)
        applicable = {i["id"] for i in builder.applicable_items(depth.sap.CHECKLIST, review)}
        self.assertTrue({"PRG-05", "INT-08", "INT-09", "PRO-03"} <= applicable)
        review.update(checklist_version="1.0.0")
        legacy = {i["id"] for i in builder.applicable_items(depth.sap.CHECKLIST, review)}
        self.assertFalse({"INT-08", "INT-09", "PRO-03"} & legacy)
