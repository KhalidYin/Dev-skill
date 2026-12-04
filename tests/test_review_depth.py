"""Current CLI contracts. Legacy workbook tests retain their historical version IDs."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

import test_review_protocol as protocol
import test_review_sap as sap

ROOT = Path(__file__).resolve().parents[1]
DEPTH = protocol.builder.depth
BODY = "阶段一出现至少3例应答时继续入组。"
SUMMARY = "阶段一出现至少4例应答时继续入组。"
PEER_URL = "https://cdn.clinicaltrials.gov/large-docs/33/NCT03773133/Prot_000.pdf"


def example(kind):
    unit, analysis, fid = ("S", "AN-S", "F-1") if kind == "protocol" else ("研究", "A1", "F-001")
    passages = [{"id": "P1", "locator": "§10", "text": BODY}, {"id": "P2", "locator": "摘要 §1", "text": SUMMARY}]
    sentences, peers = [], []
    for index, topic in enumerate(DEPTH.TOPICS):
        scope = analysis if topic in DEPTH.ANALYSIS_TOPICS else unit
        base = dict(id=f"S{index}", topic=topic, scope=scope, locator="提供的摘要 §1 和 §10 节选",
                    quote="节选仅给出继续入组条件。", meaning="该主题未在本次节选中陈述。",
                    context_locator="已提供的两句节选", context="本次只审核阶段一应答数边界。",
                    result="材料不足", rationale="缺少该主题的定义，无法核对。")
        peer = dict(id=f"C{index}", topic=topic, scope=scope, local="该主题超出所供节选",
                    action="无法判断", rationale="无法与本研究设置对应。", search="本例仅比较阶段一决策，其他资料未提供。")
        if topic == "样本量与决策":
            base.update(passage_id="P1", quote=BODY, locator="§10", meaning="3例即可继续。",
                        context_locator="摘要 §1", context=SUMMARY, synopsis_locator="摘要 §1", synopsis=SUMMARY,
                        term="至少3例", result="冲突", rationale="恰有3例时，两处规则导致相反的入组决策。",
                        finding_ids=[fid])
            sentences.append(dict(base, id="摘要原句", quote=SUMMARY, term="至少4例", passage_id="P2", locator="摘要 §1",
                                  meaning="3例时不继续，4例起继续。", context_locator="§10", context=BODY))
            peer.update(local="摘要 §1 为至少4例，§10 为至少3例。",action="调整",
                        study="NCT03773133 公开方案",version="2.0，2019-03-07",source=PEER_URL,
                        locator="§11.3.1，方案第125页",setting="一个队列以首批33例中的应答数判定是否停止，4例及以下停止。",
                        fit="可参考其明确写出阶段样本数及边界的方式。队列、假设及阶段样本量不同，阈值不能移用。",
                        rationale="按本研究设计计算核实临界应答数后统一摘要和正文。",finding_ids=[fid],search="")
        sentences.append(base)
        peers.append(peer)
    return passages,sentences,peers


def run(script, *args):
    subprocess.run([sys.executable,"-X","utf8",str(script),*map(str,args)],check=True,capture_output=True)


def produce(kind, folder):
    passages, sentences, peers = example(kind)
    output = folder / f"{kind}-semantic-review.xlsx"
    action = "请按本研究阶段一设计计算核实临界应答数，并同步摘要及统计章节，写清恰有3例应答时是否继续。"
    if kind == "protocol":
        b = protocol.make_bundle(protocol.SINGLE)
        b["review"].update(checklist_version=protocol.CHECKLIST["checklist_version"], title="合成示例 · 阶段一决策节选",
                           retrieval_status="limited",retrieval_note="已比对公开方案 §11.3.1，仅比较阶段决策。")
        b.update(passages=passages,sentences=sentences,peers=peers)
        for row in b["coverage"] + b["analysis_matrix"]:
            row["note"] = "本例只演示阶段一决策阈值。"
        b["units"][0]["scope_note"] = "合成研究，仅展示所供两句节选。"
        f = protocol.add_finding(b,"S","SEQ-01",("§10","摘要 §1"),(BODY,SUMMARY))
        f.update(comment=action,rationale=sentences[-1]["rationale"])
        path = folder/"protocol.json"
        path.write_text(json.dumps(b,ensure_ascii=False),encoding="utf8")
        run(protocol.SCRIPT,"check","--input",path)
        run(protocol.SCRIPT,"build","--input",path,"--out",output)
    else:
        review = dict(sap.REVIEW,checklist_version="1.1.0",analysis_ids=["A1"],
                      dimensions_in_scope=sap.BUILDER.DIMENSIONS,design_tags=[],title="合成示例 · 单臂阶段一决策节选",
                      limitations=["所供 SAP 节选只有摘要和统计章节的继续入组条件。"])
        f = dict(sap.FINDING,dimension="INT",type="inconsistency",severity="Major",checklist_items=["INT-03"],
                 sap_locator="SAP §10",sap_excerpt=BODY,comparator_source="SAP",comparator_locator="摘要 §1",
                 comparator_excerpt=SUMMARY,issue="阶段一继续入组阈值不一致。",recommendation=action,
                 rationale="恰有3例时两处规则给出相反的决策。")
        records = [("review",review),("document",sap.SAP_DOC),("finding",f)]
        records.extend(("passage",r) for r in passages)
        records.extend(("sentence",r) for r in sentences)
        records.extend(("peer",r) for r in peers)
        for item in sap.BUILDER.applicable_items(sap.CHECKLIST,review):
            linked = item["id"]=="INT-03"
            records.append(("coverage",dict(item_id=item["id"],status="finding" if linked else "not-assessable",
                            finding_ids=["F-001"] if linked else [],note="摘要与 §10 的入组条件冲突" if linked else "本次节选只覆盖阶段一边界。")))
        for name,r in records:
            sap.BUILDER.append_record(folder,name,json.dumps(r,ensure_ascii=False),sap.CHECKLIST)
        run(sap.SCRIPTS/"build_issue_log.py","check","--run-dir",folder)
        run(sap.SCRIPTS/"build_issue_log.py","build","--run-dir",folder,"--out",output)
    return output


class DepthTests(unittest.TestCase):
    def test_current_workbooks(self):
        for kind in ["protocol","sap"]:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                wb = load_workbook(produce(kind,Path(tmp)),rich_text=True)
                peer_title = "同类研究对照" if kind == "protocol" else "Peer study 对照"
                self.assertEqual(wb.sheetnames,["审核概览","审阅意见","原句与全文对照",peer_title])
                ws = wb["审阅意见"]
                self.assertEqual(ws.max_column,9)
                self.assertIn(BODY,str(ws["D2"].value))
                self.assertIn("原句与全文对照",ws["A2"].hyperlink.location)
                self.assertIn(peer_title,ws["G2"].hyperlink.location)
                if kind == "protocol":
                    self.assertEqual((ws["A2"].value, ws["C2"].value, ws["H2"].value), ("意见001", "主要", "待处理"))
                    self.assertEqual(ws.data_validations.dataValidation[0].formula1, '"待处理,已回复,已关闭"')
                    for sheet in (wb[peer_title], wb["原句与全文对照"]):
                        linked = [r[-1] for r in list(sheet.rows)[1:] if r[-1].value]
                        self.assertTrue(linked)
                        self.assertTrue(all(c.value == "意见001" and c.hyperlink.location == "'审阅意见'!A2" for c in linked))
                    self.assertTrue(all("check_zh" in item for item in protocol.CHECKLIST["items"]))
                self.assertTrue(any(PEER_URL in str(r[5]) for r in wb.worksheets[3].values))
                wb.close()

    def test_invalid_evidence(self):
        for failure in ["漏句","遗漏否定字","无摘要","无peer","空来源","无处置依据","歧义同义"]:
            with self.subTest(failure=failure):
                p,s,c=example("sap")
                if failure=="漏句": p[0]["text"] += "应答须经确认。"
                if failure=="遗漏否定字": p[0]["text"] = p[0]["text"].replace("继续","不继续")
                if failure=="无摘要":
                    for r in s:
                        r.pop("synopsis",None); r.pop("synopsis_locator",None)
                if failure=="无peer": c.pop()
                if failure=="空来源": c[-1]["source"]=""
                if failure=="无处置依据": c[-1]["fit"]=""
                if failure=="歧义同义": s[-1].update(result="歧义",reading_a="一样",reading_b="一样")
                with self.assertRaises(ValueError):
                    DEPTH.validate_depth(s,c,["研究"],["A1"],{"F-001": {}},p)

    def test_standalone_packages_use_same_contract(self):
        for path in ["scripts/review_depth.py","references/semantic-review.md"]:
            self.assertEqual((ROOT/"review-protocol"/path).read_bytes(),(ROOT/"review-sap"/path).read_bytes())
