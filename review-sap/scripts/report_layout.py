"""Reader-facing SAP report, ordered by statistical module and analysis."""
import re
from collections import defaultdict

from openpyxl import Workbook
from openpyxl.styles import Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink

import review_depth as depth
import reconcile as rc

# Each checklist item has one primary reading location. Findings keep all links.
MODULE_ITEMS = {
    "研究目标、终点与估计目标": "STR-04 STR-16 STR-17 INT-01 PRO-02 PRO-03",
    "研究设计、随机化与盲法": "STR-05 INT-04 INT-10 PRO-06",
    "分析人群与治疗归组": "STR-12 STR-13 STR-14 INT-02 PRO-04 PRG-06 PRG-07",
    "样本量、期中分析与决策": "STR-06 STR-08 STR-09 STR-EP-01 STR-EP-02 STR-EP-03 INT-03 INT-06 PRO-05 PRO-09",
    "统计方法与多重性": "STR-07 STR-10 STR-11 STR-18 STR-19 INT-05 PRO-07 PRO-08 PRG-10 MTH-01",
    "伴发事件、删失与缺失数据": "STR-21 INT-08 PRG-05 PRG-08 PRG-11",
    "敏感性、补充与亚组分析": "STR-20 INT-09",
    "安全性与暴露": "STR-22 PRO-11 PRG-09 PRG-12",
    "数据衍生、访视与输出": "STR-15 INT-07 INT-11 PRO-10 PRG-01 PRG-02 PRG-03 PRG-04 PRG-13 PRG-14 PRG-15 PRG-16",
    "文件版本、变更与规范": "STR-01 STR-02 STR-03 STR-23 STR-24 INT-12 PRO-01 PRO-12",
}
MODULES = list(MODULE_ITEMS)
ITEM_MODULE = {item: module for module, items in MODULE_ITEMS.items() for item in items.split()}
TOPIC_MODULE = {
    "终点": MODULES[0], "估计目标与伴发事件": MODULES[0],
    "随机化": MODULES[1], "盲法": MODULES[1], "分析集": MODULES[2],
    "样本量与决策": MODULES[3], "统计方法与假设": MODULES[4],
    "删失": MODULES[5], "缺失与敏感性": MODULES[5], "敏感性": MODULES[6],
}
SEVERITY_LABELS = {"Critical": "严重", "Major": "主要", "Minor": "次要",
                   "Editorial": "编辑性", "n/a": "不适用"}
SEVERITIES = list(SEVERITY_LABELS)
STATUS_LABELS = {"Open": "待处理", "Accepted": "已采纳", "Rejected": "未采纳",
                 "Resolved": "已解决", "Closed": "已关闭"}
COVERAGE_LABELS = {"pass": "通过", "finding": "发现问题", "not-applicable": "不适用",
                   "not-assessable": "无法评估"}
MATCH_LABELS = {"match": "一致", "mismatch": "不一致", "sap-only": "仅统计分析计划列明",
                "protocol-only": "仅研究方案列明", "declared-change": "已声明变更", "unclear": "尚不明确"}
DIMENSION_LABELS = {"STR": "结构完整性", "INT": "内部一致性", "PRO": "与方案的一致性",
                    "PRG": "可编程性", "MTH": "统计方法与估计目标的匹配性"}
CONFIDENCE_LABELS = {"high": "高", "medium": "中", "low": "低"}
VERIFICATION_LABELS = {"self": "自行核验", "independent-confirmed": "独立复核确认",
                       "independent-disputed": "独立复核有异议"}
ROLE_LABELS = {"sap": "统计分析计划", "protocol": "研究方案", "protocol-amendment": "方案修订",
               "tfl_shells": "统计输出样表", "crf": "病例报告表", "dmc_charter": "数据监查委员会章程",
               "sponsor_sop": "申办方标准操作规程", "prior_sap": "既往统计分析计划", "other": "其他资料",
               "iwrs": "交互式网络随机化系统", "coding-spec": "编码规范", "template": "模板",
               "agency": "监管机构文件", "dmp": "数据管理计划", "collection-spec": "数据采集规范",
               "external-spec": "外部数据规范", "adam-spec": "分析数据集规范"}
SCOPE_LABELS = {"full": "全文", "excerpt": "节选", "unavailable": "未提供"}
KIND_LABELS = {"requirement": "方案要求", "analysis": "分析", "element": "要素", "rule": "规则",
               "output": "统计输出", "clause": "条款", "field": "字段", "derivation": "衍生规则"}
COLORS = {"Critical": "F4B6AF", "Major": "FAD7A0", "Minor": "F9EAC2", "Editorial": "DFE9F2"}


def natural_key(value):
    return tuple((1, int(part)) if part.isdigit() else (0, part.casefold())
                 for part in re.split(r"(\d+)", value))


def record_number(code, label):
    # Validated finding, document and parameter IDs have a fixed numeric suffix.
    return label + code.rsplit("-", 1)[1]


def opinion_number(code):
    return record_number(code, "意见")


def opinion_list(codes):
    return "、".join(opinion_number(code) for code in codes)


def check_number(code):
    prefix, digits = code.rsplit("-", 1)
    names = {"STR": "结构", "STR-EP": "早期设计", "INT": "内部一致性",
             "PRO": "方案一致性", "PRG": "可编程性", "MTH": "方法匹配"}
    return names[prefix] + digits


def numbered(codes, label):
    # Arbitrary staging IDs, including non-numeric IDs, must remain distinct.
    return {code: f"{label}{index:03d}" for index, code in enumerate(codes, 1)}


def record_numbers(records, label):
    return numbered(sorted((r["id"] for r in records), key=lambda code: (natural_key(code), code)), label)


def module_for(finding):
    return finding.get("report_module") or next(
        (ITEM_MODULE[item] for item in finding["checklist_items"] if item in ITEM_MODULE), MODULES[-1])


def validate_presentation(findings, sentences, peers, scopes):
    for finding in findings.values():
        if finding.get("report_module") and finding["report_module"] not in MODULES:
            raise ValueError(f"{finding['finding_id']}: unknown report_module")
        scope = finding.get("report_scope")
        linked = {r["scope"] for r in sentences if finding["finding_id"] in r.get("finding_ids", [])}
        if scope and (scope not in scopes or scope not in linked):
            raise ValueError(f"{finding['finding_id']}: report_scope needs linked sentence evidence")
    for peer in peers:
        for fid in peer.get("finding_ids", []):
            if not any(fid in row.get("finding_ids", []) and row["scope"] == peer["scope"]
                       and row["topic"] == peer["topic"] for row in sentences):
                raise ValueError(f"{peer['id']}: peer support needs matching opinion scope and topic")


def build(grouped, checklist, statuses):
    review = grouped["review"][0]
    scopes = (review.get("unit_ids") or ["研究"]) + review["analysis_ids"]
    scope_order = {scope: index for index, scope in enumerate(scopes)}
    scope_labels = numbered(review["analysis_ids"], "分析")
    scope_labels.update(numbered(review.get("unit_ids") or [], "研究部分"))
    if not review.get("unit_ids"):
        scope_labels["研究"] = "研究"
    for scope in scopes:
        if scope != "研究" and re.search(r"[\u3400-\u9fff]", scope):
            scope_labels[scope] += " · " + scope
    sentence_numbers = record_numbers(grouped["sentence"], "原句")
    docs = {d["document_id"]: d for d in grouped["document"]}
    linked = defaultdict(list)
    supporting_peers = defaultdict(list)
    for row in grouped["sentence"]:
        for fid in row.get("finding_ids", []):
            linked[fid].append(row)
    for peer in grouped["peer"]:
        for fid in peer.get("finding_ids", []):
            supporting_peers[fid].append(peer)

    def finding_scopes(f):
        explicit = f.get("report_scope")
        return [explicit] if explicit else sorted({r["scope"] for r in linked[f["finding_id"]]}, key=scope_order.get)

    def finding_key(f):
        return (MODULES.index(module_for(f)),
                min((scope_order[s] for s in finding_scopes(f)), default=len(scopes)),
                SEVERITIES.index(f["severity"]), natural_key(f["sap_locator"]), f["finding_id"])

    findings = sorted(grouped["finding"], key=finding_key)
    rank = {f["finding_id"]: index for index, f in enumerate(findings)}
    finding_map = {f["finding_id"]: f for f in findings}

    def evidence_key(row):
        related = sorted(row.get("finding_ids", []), key=lambda fid: rank[fid])
        module = module_for(finding_map[related[0]]) if related else TOPIC_MODULE.get(row["topic"], MODULES[-1])
        return (MODULES.index(module), scope_order[row["scope"]],
                min((rank[fid] for fid in related), default=len(rank)),
                natural_key(row["locator"]), natural_key(row["id"]))

    sentences = sorted(grouped["sentence"], key=evidence_key)
    wb = Workbook()
    wb.remove(wb.active)
    summary = depth.sheet(wb, "审核概览", ["项目", "审核结论与阅读入口"], [32, 105], [
        ["SAP", review["title"]], ["审核日期", review["review_date"]],
        ["检查表版本", review["checklist_version"]],
        ["阅读顺序", "先看本页重点与材料缺口，再按模块阅读审阅意见，通过编号查阅原句和跨文件证据。"],
        ["排序规则", "模块 → 研究部分或分析登记顺序 → 严重度 → SAP 位置。问题编号保留用于跟踪。"],
        ["复核要求", "AI 辅助审核草稿，由合格统计师逐项确认。"],
        ["材料与范围限制", depth.join(*review["limitations"]) or "未登记限制，具体覆盖见检查项覆盖。"],
    ])
    tracking_labels = [STATUS_LABELS[status] for status in statuses]
    for column, labels in [("D", SEVERITY_LABELS.values()), ("I", tracking_labels)]:
        for label in labels:
            summary.append([label, f"=COUNTIF(审阅意见!{column}:{column},A{summary.max_row + 1})"])

    def support(f):
        doc = docs.get(f["comparator_source"], {})
        parts = [depth.join("SAP 原文", f["sap_locator"], f["sap_excerpt"])]
        if f["comparator_source"]:
            source = record_number(f["comparator_source"], "资料") if doc else "SAP"
            parts.append(depth.join("直接对照", source, doc.get("title"),
                                    doc.get("version"), f["comparator_locator"], f["comparator_excerpt"]))
        for peer in sorted(supporting_peers[f["finding_id"]], key=lambda p: natural_key(p["id"])):
            parts.append(depth.join("补充支持 · " + (peer.get("study") or "同类研究"),
                                    peer.get("version"), peer.get("locator"), peer.get("source"),
                                    "参考设置\n" + peer.get("setting", "未取得可用设置"),
                                    "适用性\n" + peer.get("fit", peer["rationale"]),
                                    "对本意见的支持\n" + peer["rationale"], peer.get("search")))
        # Unlinked search records remain in staging; only linked support enters the report.
        if not supporting_peers[f["finding_id"]] and f.get("peer_note"):
            parts.append("参考资料说明\n" + f["peer_note"])
        parts.append(depth.join("检查依据", "、".join(check_number(i) for i in f["checklist_items"]),
                                "维度 · " + DIMENSION_LABELS[f["dimension"]],
                                "置信度 · " + CONFIDENCE_LABELS[f["confidence"]],
                                "核验 · " + VERIFICATION_LABELS[f["verification"]]))
        return "\n\n".join(parts)

    analysis_names = {n["object"]: n["topic"] for n in grouped["inventory"] if n["kind"] == "analysis"}
    rows = [[opinion_number(f["finding_id"]), module_for(f),
             depth.join(*(scope_labels[s] + (" · " + analysis_names[s] if s in analysis_names else "") for s in finding_scopes(f))),
             SEVERITY_LABELS[f["severity"]], depth.join(f["issue"], f["judgment"]), f["rationale"],
             f["recommendation"], support(f), STATUS_LABELS["Open"], ""] for f in findings]
    opinions = depth.sheet(wb, "审阅意见",
                           ["编号", "审核模块", "研究部分／分析", "级别", "问题与审阅判断", "影响与理由",
                            "修改意见", "依据与补充支持", "状态", "回复与复核"],
                           [13, 27, 24, 13, 48, 38, 44, 60, 14, 32], rows)
    opinions.freeze_panes = "E2"
    validation = DataValidation(type="list", formula1='"' + ",".join(tracking_labels) + '"', showErrorMessage=True)
    opinions.add_data_validation(validation)
    validation.add(f"I2:I{max(500, opinions.max_row)}")
    opinion_rows = {f["finding_id"]: index for index, f in enumerate(findings, 2)}
    for module in MODULES:
        members = [f for f in findings if module_for(f) == module]
        message = f"{len(members)} 条意见" if members else "本模块无已登记意见，覆盖及未评估项见检查项覆盖。"
        rc.literal(summary, [module, message])
        if members:
            cell = summary.cell(summary.max_row, 1)
            cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'审阅意见'!A{opinion_rows[members[0]['finding_id']]}")
        for f in members:
            if f["severity"] in {"Critical", "Major"}:
                rc.literal(summary, [opinion_number(f["finding_id"]) + " · " + SEVERITY_LABELS[f["severity"]], f["issue"]])
    for index, f in enumerate(findings, 2):
        cell = opinions.cell(index, 4)
        cell.fill = PatternFill("solid", fgColor=COLORS.get(f["severity"], "FFFFFF"))
        if index == 2 or module_for(findings[index - 3]) != module_for(f):
            for cell in opinions[index]:
                cell.border = Border(top=Side(style="medium", color="23445E"))
            opinions.cell(index, 2).font = Font(bold=True, color="23445E")

    evidence = depth.sheet(wb, "原句与全文对照",
        ["编号", "研究部分／分析", "主题", "原句及位置", "统计含义", "摘要／上下文及位置", "判定", "解释与后果", "意见编号"],
        [15, 24, 25, 52, 45, 52, 18, 48, 18],
        [[sentence_numbers[r["id"]], scope_labels[r["scope"]], r["topic"], depth.join(r["locator"], r["quote"]), r["meaning"],
          depth.join(r.get("synopsis_locator"), r.get("synopsis"), r["context_locator"], r["context"]), r["result"],
          depth.join(r.get("reading_a"), r.get("reading_b"), r["rationale"]), opinion_list(r.get("finding_ids", []))]
         for r in sentences])
    for index, record in enumerate(sentences, 2):
        for fid in record.get("finding_ids", []):
            link = opinions.cell(opinion_rows[fid], 1)
            if link.hyperlink is None:
                link.hyperlink = Hyperlink(ref=link.coordinate, location=f"'原句与全文对照'!A{index}")
        links = record.get("finding_ids", [])
        if links:
            cell = evidence.cell(index, 9)
            cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'审阅意见'!A{opinion_rows[links[0]]}")

    coverage = sorted(grouped["coverage"], key=lambda r: (MODULES.index(ITEM_MODULE[r["item_id"]]), natural_key(r["item_id"])))
    basis = {b["id"]: b for b in checklist["basis_register"]}
    depth.sheet(wb, "检查项覆盖", ["模块", "检查项", "检查内容", "结论", "确认位置或限制", "意见编号", "检查依据"],
        [28, 15, 64, 20, 54, 18, 60],
        [[ITEM_MODULE[r["item_id"]], check_number(r["item_id"]), checklist["by_id"][r["item_id"]]["check_zh"],
          COVERAGE_LABELS[r["status"]], r["note"], opinion_list(r["finding_ids"]),
          depth.join(*(depth.join(basis[b["id"]]["citation"], b["locator"], basis[b["id"]]["url"])
                       for b in checklist["by_id"][r["item_id"]]["basis"]))] for r in coverage])
    depth.sheet(wb, "参数对照", ["编号", "类别", "参数", "SAP 值及位置", "研究方案值及位置", "判定", "说明", "意见编号"],
        [14, 24, 28, 48, 48, 20, 48, 18],
        [[record_number(r["row_id"], "参数"), r["group"], r["parameter"], depth.join(r["sap_locator"], r["sap_value"]),
          depth.join(r["protocol_locator"], r["protocol_value"]), MATCH_LABELS[r["match"]], r["note"], opinion_list(r["finding_ids"])]
         for r in sorted(grouped["crosswalk"], key=lambda r: (natural_key(r["group"]), natural_key(r["row_id"])))])
    depth.sheet(wb, "资料与范围", ["编号", "角色", "标题", "版本", "日期", "范围", "文件", "提取限制"],
        [14, 22, 40, 16, 16, 18, 44, 55],
        [[record_number(d["document_id"], "资料"), ROLE_LABELS[d["role"]], d["title"], d["version"], d["date"], SCOPE_LABELS[d["scope"]],
          d["file_name"], d.get("inventory_gap")] for d in sorted(docs.values(), key=lambda d: d["document_id"])])
    render_comparisons(wb, grouped, docs, scope_labels, rank)
    return wb, rank


def build_focused(grouped, checklist, statuses):
    """Build a concise 2-sheet (or 3-sheet with crosswalk) workbook for focused SAP review."""
    review = grouped["review"][0]
    docs = {d["document_id"]: d for d in grouped["document"]}

    def finding_key(f):
        return (MODULES.index(module_for(f)), SEVERITIES.index(f["severity"]),
                natural_key(f["sap_locator"]), f["finding_id"])

    findings = sorted(grouped["finding"], key=finding_key)
    rank = {f["finding_id"]: index for index, f in enumerate(findings)}

    wb = Workbook()
    wb.remove(wb.active)
    summary = depth.sheet(wb, "审核概览", ["项目", "审核结论与阅读入口"], [32, 105], [
        ["SAP", review["title"]],
        ["审核日期", review["review_date"]],
        ["审阅模式", "快速审阅（focused）— 仅输出已识别核心问题与定位证据，未执行全量检查项覆盖、逐句原文登记及跨文件全清单留痕。"],
        ["检查表版本", review["checklist_version"]],
        ["排序规则", "模块 → 严重度 → SAP 位置。问题编号保留用于跟踪。"],
        ["复核要求", "审阅草稿供合格统计师逐项确认。"],
        ["材料与范围限制", depth.join(*review.get("limitations", [])) or "快速审阅模式仅核查核心统计问题，未登记全量覆盖。"],
    ])
    for d in sorted(docs.values(), key=lambda x: x["document_id"]):
        rc.literal(summary, [
            f"{record_number(d['document_id'], '资料')} · {ROLE_LABELS.get(d['role'], d['role'])}",
            depth.join(d["title"], f"v{d['version']}", d.get("date"), d.get("file_name")),
        ])
    tracking_labels = [STATUS_LABELS[status] for status in statuses]
    for column, labels in [("C", SEVERITY_LABELS.values()), ("I", tracking_labels)]:
        for label in labels:
            summary.append([label, f"=COUNTIF(审阅意见!{column}:{column},A{summary.max_row + 1})"])

    def support(f):
        doc = docs.get(f["comparator_source"], {})
        parts = []
        if f["comparator_source"]:
            source = record_number(f["comparator_source"], "资料") if doc else "SAP"
            parts.append(depth.join("直接对照", source, doc.get("title"),
                                    doc.get("version"), f["comparator_locator"], f["comparator_excerpt"]))
        if f.get("peer_note"):
            parts.append("参考资料说明\n" + f["peer_note"])
        item_text = "、".join(check_number(i) for i in f["checklist_items"]) if f["checklist_items"] else "研究专项"
        parts.append(depth.join("检查依据", item_text,
                                "维度 · " + DIMENSION_LABELS[f["dimension"]],
                                "置信度 · " + CONFIDENCE_LABELS[f["confidence"]],
                                "核验 · " + VERIFICATION_LABELS[f["verification"]]))
        return "\n\n".join(parts)

    rows = [[
        opinion_number(f["finding_id"]),
        module_for(f),
        SEVERITY_LABELS[f["severity"]],
        depth.join(f["sap_locator"], f["sap_excerpt"]),
        depth.join(f["issue"], f.get("judgment", "")),
        f["rationale"],
        f["recommendation"],
        support(f),
        STATUS_LABELS["Open"],
        "",
    ] for f in findings]
    opinions = depth.sheet(
        wb, "审阅意见",
        ["编号", "审核模块", "级别", "SAP 位置与原文", "问题与审阅判断", "影响与理由",
         "修改意见", "依据与补充支持", "状态", "回复与复核"],
        [13, 27, 13, 44, 46, 38, 44, 56, 14, 30], rows,
    )
    opinions.freeze_panes = "D2"
    validation = DataValidation(type="list", formula1='"' + ",".join(tracking_labels) + '"', showErrorMessage=True)
    opinions.add_data_validation(validation)
    validation.add(f"I2:I{max(500, opinions.max_row)}")

    opinion_rows = {f["finding_id"]: index for index, f in enumerate(findings, 2)}
    for module in MODULES:
        members = [f for f in findings if module_for(f) == module]
        if not members:
            continue
        rc.literal(summary, [module, f"{len(members)} 条意见"])
        cell = summary.cell(summary.max_row, 1)
        cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'审阅意见'!A{opinion_rows[members[0]['finding_id']]}")
        for f in members:
            if f["severity"] in {"Critical", "Major"}:
                rc.literal(summary, [opinion_number(f["finding_id"]) + " · " + SEVERITY_LABELS[f["severity"]], f["issue"]])

    for index, f in enumerate(findings, 2):
        cell = opinions.cell(index, 3)
        cell.fill = PatternFill("solid", fgColor=COLORS.get(f["severity"], "FFFFFF"))
        if index == 2 or module_for(findings[index - 3]) != module_for(f):
            for c in opinions[index]:
                c.border = Border(top=Side(style="medium", color="23445E"))
            opinions.cell(index, 2).font = Font(bold=True, color="23445E")

    if grouped["crosswalk"]:
        depth.sheet(
            wb, "参数对照", ["编号", "类别", "参数", "SAP 值及位置", "研究方案值及位置", "判定", "说明", "意见编号"],
            [14, 24, 28, 48, 48, 20, 48, 18],
            [[record_number(r["row_id"], "参数"), r["group"], r["parameter"], depth.join(r["sap_locator"], r["sap_value"]),
              depth.join(r["protocol_locator"], r["protocol_value"]), MATCH_LABELS[r["match"]], r["note"],
              opinion_list(r["finding_ids"])]
             for r in sorted(grouped["crosswalk"], key=lambda r: (natural_key(r["group"]), natural_key(r["row_id"])))],
        )
    return wb, rank


def render_comparisons(wb, grouped, docs, scope_labels, rank):
    nodes = grouped["inventory"]
    node_numbers = record_numbers(nodes, "条目")
    display_nodes = []
    for n in nodes:
        gaps = [dict(gap, finding_id=opinion_number(gap["finding_id"])) if gap.get("finding_id") else gap
                for gap in n.get("attribute_gaps", [])]
        obj = n["object"]
        if n["side"] == "sap":
            obj = scope_labels.get(obj, obj)
        display_nodes.append(dict(n, id=node_numbers[n["id"]], kind=KIND_LABELS[n["kind"]],
                                  object=obj, attribute_gaps=gaps))
    comparisons = grouped["comparison"]
    numbers = record_numbers(comparisons, "核对")
    rows = []
    for r in sorted(comparisons, key=lambda r: (
            min((rank[fid] for fid in r.get("finding_ids", [])), default=len(rank)),
            natural_key(r["topic"]), natural_key(r["id"]))):
        searched = r.get("searched_doc")
        rows.append(dict(r, id=numbers[r["id"]], left=node_numbers.get(r.get("left")),
                         right=node_numbers.get(r.get("right")),
                         searched_doc=record_number(searched, "资料") if searched in docs else searched,
                         finding_ids=[opinion_number(fid) for fid in r.get("finding_ids", [])]))
    rc.render(wb, wb["审核概览"], rc.enabled("sap", {d["role"] for d in docs.values()}),
              display_nodes, rows, docs)
