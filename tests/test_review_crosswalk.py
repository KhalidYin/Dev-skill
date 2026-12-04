"""Exercise the current SAP and TFL review entry points with synthetic evidence."""
import json
from pathlib import Path
import tempfile
import unittest

from openpyxl import load_workbook

import test_review_depth as depth
import test_review_tfl_shell as tfl

rc = tfl.builder.rc


def node(key, side, kind, doc, obj, topic, locator, text, **extra):
    return dict(id=key, side=side, kind=kind, doc=doc, object=obj, topic=topic,
                locator=locator, text=text, **extra)


def comparison(key, panel, topic, left, right, result, reason, action, **extra):
    return dict(id=key, panel=panel, topic=topic, left=left, right=right, result=result,
                reason=reason, action=action, **extra)


def tfl_example():
    b = tfl.fixture("single-arm")
    b["shells"] = b["shells"][:1]
    b["documents"].extend([dict(b["documents"][0], id="V", role="protocol-amendment",
                                title="有效方案修订"), dict(b["documents"][0], id="M", role="adam-spec", title="派生规范")])
    for doc in b["documents"]:
        doc.update(scope="full", location="合成材料 / " + doc["title"])
    b["review"].update(title="合成演示 · 给药完成率", checklist_version="0.2.0",
                       study_context="单臂描述性给药汇总", scope="仅演示一张表及配套微型文件",
                       limitations="其余检查项未在本例评估。")
    b["analyses"][0].update(title="给药完成率", locator="§8")
    b["shells"][0].update(title="给药完成率", locator="表 1")
    tfl.fill_checks(b)
    tfl.finding(b)
    b["findings"][0].update(type="omission", comment="表 1 仅列完成比例，缺少 SAP 要求的双侧 95% CI。",
        judgment="预设区间在样表中无展示位置。", rationale="读者无法判断完成率估计的精度。",
        recommendation="在比例后增加双侧 95% CI 列，脚注标明 SAP 指定的精确法。",
        peer_note="本项由 SAP §8 明确约定，无需以其他研究裁定。",
        evidence=[tfl.ev("S","表 1 全表及通用脚注","完成率 n/N (%)"),
                  tfl.ev("P","§8","报告双侧 95% 精确置信区间。")])
    tfl.review_check(b,"T1","NOTE-02").update(status="not-assessable",finding_ids=[],note="脚注其余内容未评估。")
    tfl.review_check(b,"T1","ANA-02").update(status="finding",finding_ids=["F001"],note="区间缺失。")
    b["inventory"] = [
        node("v","protocol","requirement","V","V1","给药完成率","修订 §3","汇总完成给药者比例及双侧 95% CI。"),
        node("a","sap","analysis","P","A1","给药完成率","§8","汇总完成给药者比例。",target="descriptive"),
        node("a1","sap","element","P","A1","给药完成标志","§8","按给药记录判断是否完成。",data_use="required"),
        node("a2","sap","element","P","A1","区间","§8","报告双侧 95% 精确置信区间。",data_use="none"),
        node("t","shell","output","S","T1","给药完成率","表 1","给药完成率"),
        node("t1","shell","element","S","T1","给药完成标志","表 1 行 1","完成率 n/N (%)",data_use="required"),
        node("f","field","field","C","EX","给药完成状态","EX.STATUS","完成/未完成"),
        node("m","adam","derivation","M","ADEX","完成标志","ADEX.COMPFL","当 EX.STATUS 为完成时赋 Y。")]
    b["comparison"] = [
        comparison("P1",rc.PS,"给药完成率","v","a","一致","同一目标。","保留。"),
        comparison("P2",rc.PS,"完成标志","v","a1","合理细化","SAP 明确判断用的资料。","保留。"),
        comparison("P3",rc.PS,"区间","v","a2","合理细化","区间水平一致，SAP 指定算法。","保留。"),
        comparison("S1",rc.ST,"给药完成率","a","t","已定位输出","表 1 对应该分析。","见元素行。"),
        comparison("S2",rc.ST,"完成标志","a1","t1","一致","行项目对应预设完成状态。","保留。"),
        comparison("S3",rc.ST,"区间","a2","","部分遗漏","表 1 缺区间列。","新增区间列及方法脚注。",
                   searched="表 1 全部行、列、脚注和输出目录",searched_doc="S",finding_ids=["F001"]),
        comparison("D1",rc.DA,"分析输入","a1","m","一致","使用完成标志。","保留。"),
        comparison("D2",rc.DA,"输出输入","t1","m","一致","计数使用完成标志。","保留。"),
        comparison("D3",rc.DA,"派生输入","m","f","一致","输入为原始给药状态。","保留。"),
        comparison("D4",rc.DB,"字段去向","f","m","一致","进入 ADEX.COMPFL。","保留。")]
    return b


def sap_example(folder):
    depth.produce("sap",folder)
    builder=depth.sap.BUILDER
    source=folder/builder.STAGING_NAME
    staged=[
        json.loads(line) for line in source.read_text("utf8").splitlines()]
    for row in staged:
        if row["_type"]=="review":
            row["checklist_version"]="1.2.0"
        elif row["_type"]=="document":
            row["scope"]="excerpt"
        elif row["_type"]=="finding":
            row.update(judgment="方案和 SAP 摘要均要求至少4例，SAP 正文阈值与二者冲突。",
                       comparator_source="DOC-02", comparator_locator="有效方案 §9", comparator_excerpt=depth.SUMMARY,
                       peer_note="同类方案及可比性见 Peer study 对照的样本量与决策行。")
    source.write_text("".join(json.dumps(r,ensure_ascii=False)+"\n" for r in staged),encoding="utf8")
    additions=[
        ("coverage",dict(item_id="PRO-03",status="not-assessable",note="提供的方案节选仅说明阶段一决策。")),
        ("document",dict(depth.sap.PROTOCOL_DOC,scope="excerpt")),
        ("inventory",node("p","protocol","requirement","DOC-02","V1","应答阈值","有效方案 §9",depth.SUMMARY)),
        ("inventory",node("a","sap","analysis","DOC-01","A1","入组决策","§10",depth.BODY,target="decision")),
        ("inventory",node("e","sap","element","DOC-01","A1","应答阈值","§10",depth.BODY,data_use="none"))]
    additions.extend([
        ("comparison",comparison("P1",rc.PS,"阶段一继续入组","p","a","一致","双方均预设以应答数决定是否继续。","阈值另行核对。")),
        ("comparison",comparison("P2",rc.PS,"应答阈值","p","e","规则冲突","恰有3例时，SAP 正文会继续入组，方案要求停止。",
                                 "按有效方案统一 SAP 正文和摘要，复核阈值边界。",finding_ids=["F-001"]))])
    for kind,row in additions:
        builder.append_record(folder,kind,json.dumps(row,ensure_ascii=False),depth.sap.CHECKLIST)
    result=folder/"sap-crosswalk.xlsx"
    depth.run(depth.sap.SCRIPTS/"build_issue_log.py","check","--run-dir",folder)
    depth.run(depth.sap.SCRIPTS/"build_issue_log.py","build","--run-dir",folder,"--out",result)
    return result


class CrosswalkTests(unittest.TestCase):
    def test_both_current_cli_workbooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            b=tfl_example()
            source=d/"example.json"
            source.write_text(json.dumps(b,ensure_ascii=False),encoding="utf8")
            out=d/"tfl.xlsx"
            depth.run(tfl.SCRIPT,"check","--input",source)
            depth.run(tfl.SCRIPT,"build","--input",source,"--out",out,"--details")
            with out.open("rb") as handle:
                wb=load_workbook(handle)
                self.assertTrue(all(p in wb.sheetnames for p in rc.PANELS))
                self.assertEqual(wb[rc.ST]["E4"].value,"部分遗漏")
                self.assertEqual(wb.sheetnames[:4], ["审核概览", "审阅意见", "分析与样表对照", "检查项明细"])
                ws = wb["审阅意见"]
                self.assertEqual((ws["A2"].value, ws["C2"].value, ws["G2"].value), ("意见001","主要","待处理"))
                self.assertEqual(ws.data_validations.dataValidation[0].formula1, '"待处理,已回复,已关闭"')
                self.assertEqual(wb[rc.ST]["I4"].value,ws["A2"].value)
                self.assertEqual(wb[rc.ST]["I4"].hyperlink.location,"'审阅意见'!A2")
                self.assertIn("精确法",ws["K2"].value)
                self.assertTrue(all("check_zh" in item for item in tfl.CORE["items"]))
                self.assertTrue(any(r[-1]=="意见001" and r[3]=="发现问题" for r in wb["检查项明细"].values))
                wb.close()
            wb=load_workbook(sap_example(d))
            self.assertIn(rc.PS,wb.sheetnames)
            self.assertNotIn(rc.ST,wb.sheetnames)
            comparisons = {row[0]: row for row in wb[rc.PS].iter_rows(min_row=2, values_only=True)}
            self.assertEqual(comparisons["核对002"][4],"规则冲突")
            self.assertEqual(comparisons["核对002"][8],"意见001")
            wb.close()

    def test_reject_false_assurance(self):
        for failure in ("skip","wrong role","partial source","false pass","missing parent","unlinked","estimand"):
            with self.subTest(failure=failure):
                b=tfl_example()
                rows=b["comparison"]
                if failure=="skip": rows.pop()
                if failure=="wrong role": b["inventory"][-1]["doc"]="S"
                if failure=="partial source": b["documents"][0]["scope"]="excerpt"
                if failure=="false pass": rows[3]["result"]="一致"
                if failure=="missing parent": b["shells"][0]["analysis_ids"]=[]
                if failure=="unlinked": rows[5]["finding_ids"]=[]
                if failure=="estimand": b["inventory"][1]["target"]="estimand"
                with self.assertRaises(ValueError): tfl.validate(b)

    def test_field_evidence_and_inherited_issue(self):
        b=tfl_example()
        row=tfl.review_check(b,"T1","DATA-01")
        row.update(status="pass",evidence=[tfl.ev("C","EX.STATUS")])
        tfl.validate(b)
        b["comparison"][-2].update(right="",result="材料不足",searched="外部字段缺少映射")
        with self.assertRaisesRegex(ValueError,"field evidence"): tfl.validate(b)
        b=tfl_example()
        b["findings"][0]["target_ids"].append("A1")
        tfl.review_check(b,"A1","MAP-01").update(status="finding",finding_ids=["F001"])
        b["comparison"][1].update(result="规则冲突",finding_ids=["F001"])
        b["comparison"][4].update(result="一致但受上游影响",finding_ids=["F001"])
        tfl.validate(b)
        b["comparison"][1].update(result="一致",finding_ids=[])
        with self.assertRaisesRegex(ValueError,"same upstream issue"): tfl.validate(b)

    def test_whole_omission_extra_output_and_upstream_clause(self):
        b=tfl_example()
        a2=dict(b["analyses"][0], id="A2", title="补充分析")
        b["analyses"].append(a2)
        b["documents"].append(dict(b["documents"][0],id="R",role="agency"))
        b["inventory"].extend([
            node("a3","sap","analysis","P","A2","补充分析","§9","按实际治疗作补充汇总。",target="descriptive"),
            node("a4","sap","element","P","A2","分析集","§9","实际治疗集。",data_use="none"),
            node("extra","shell","element","S","T1","附加统计量","表 1 行 4","事后 P 值",data_use="none"),
            node("cl","basis","clause","R","R1","监管约定","纪要 §2","提供给药完成率。",destination="both")])
        for key in ("a3","a4"):
            b["comparison"].append(comparison("P"+key,rc.PS,"补充分析","",key,"合理新增","增加描述性汇总以解释暴露。",
                                  "保留并注明分析角色。",searched="有效修订全文",searched_doc="V"))
            b["comparison"].append(comparison("S"+key,rc.ST,"补充分析",key,"","整项缺失" if key=="a3" else "部分遗漏",
                                  "目录及各表均未覆盖。","补充样表。",searched="完整目录及全部样表",searched_doc="S",finding_ids=["F002"]))
        b["comparison"].extend([
            comparison("X",rc.ST,"额外统计量","","extra","额外项待判","SAP 无预设检验。","确认用途。",
                       searched="SAP 全文",searched_doc="P",finding_ids=["F001"]),
            comparison("U1",rc.UP,"监管约定","cl","a","一致","已落实到 SAP。","保留。"),
            comparison("U2",rc.UP,"监管约定","cl","t","一致","已体现于表 1。","保留。")])
        b["findings"].append(dict(b["findings"][0], id="F002", target_ids=["A2"], comment="遗漏补充分析。",
                                  recommendation="为补充分析增加表。", evidence=[tfl.ev("P","§9")]))
        tfl.fill_checks(b)
        tfl.review_check(b,"A2","MAP-01").update(status="finding",finding_ids=["F002"])
        tfl.review_check(b,"T1","ANA-02").update(status="finding",finding_ids=["F001"])
        tfl.validate(b)
        b["comparison"].pop()
        with self.assertRaisesRegex(ValueError,"basis destinations"): tfl.validate(b)

    def test_standalone_packages_identical(self):
        for file in ("scripts/reconcile.py","references/cross-document-review.md"):
            self.assertEqual((tfl.ROOT/"review-sap"/file).read_bytes(),(tfl.SKILL/file).read_bytes())
