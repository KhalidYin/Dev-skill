"""Build an evidence-linked TFL mock-shell review workbook."""
from __future__ import annotations

import argparse
import io
import json
import sys
from collections import Counter
from pathlib import Path

import yaml
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reconcile as rc
import report_zh as zh

CHECKLIST = Path(__file__).resolve().parents[1] / "assets" / "checklist.yaml"
STATES = {"pass", "finding", "not-applicable", "not-assessable"}
PRIORITIES = {"Critical", "Major", "Minor", "Editorial", "Query"}
REVIEW_MODES = {"full", "focused"}
TRACKING = ("Open", "Responded", "Closed")
COLLECTION_ROLES = {"crf", "collection-spec", "external-spec"}
ROLES = COLLECTION_ROLES | rc.EXTRA_ROLES | {"protocol-amendment","dmc_charter","sponsor_sop"} | {"shell", "sap", "protocol", "convention", "adam-spec", "reference", "other"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text_fields(row, names, label):
    require(isinstance(row, dict), f"{label}: object required")
    for name in names.split():
        require(isinstance(row.get(name), str) and row[name].strip(), f"{label}: missing {name}")


def list_ids(row, key):
    values = row.get(key, [])
    require(isinstance(values, list) and all(isinstance(v, str) and v.strip() for v in values),
            f"{key}: ID list required")
    require(len(set(values)) == len(values), f"{key}: duplicate IDs")
    return values


def indexed(bundle, key, fields):
    rows = bundle.get(key)
    require(isinstance(rows, list), f"{key}: list required")
    result = {}
    for row in rows:
        text_fields(row, "id " + fields, key)
        require(row["id"] not in result, f"{key}: duplicate {row['id']}")
        result[row["id"]] = row
    return result


def evidence(records, docs, label):
    require(isinstance(records, list) and records, f"{label}: evidence required")
    for row in records:
        text_fields(row, "doc_id locator text", label)
        require(row["doc_id"] in docs, f"{label}: unknown evidence document")


def resolve_mode(review, cli_mode=None):
    declared = review.get("review_mode")
    if declared is not None and declared != "":
        require(declared in REVIEW_MODES, f"Unknown review_mode: {declared}")
    if cli_mode is not None:
        require(cli_mode in REVIEW_MODES, f"Unknown review_mode: {cli_mode}")
        if declared and declared != cli_mode:
            require(False, f"review.review_mode ({declared}) disagrees with --mode ({cli_mode})")
        return cli_mode
    return declared or "full"


def intake(bundle, checklist, *, mode=None):
    require(isinstance(bundle, dict), "Review must be an object")
    review = bundle.get("review")
    text_fields(review, "title date checklist_version study_context scope limitations", "review")
    effective_mode = resolve_mode(review, mode)
    require(review["checklist_version"] in {checklist["checklist_version"],"0.1.0"}, "Checklist version mismatch")
    docs = indexed(bundle, "documents", "role title version date location")
    require(all(d["role"] in ROLES for d in docs.values()), "Unknown document role")
    shells = indexed(bundle, "shells", "document_id type title locator")
    require(shells, "At least one shell required")
    if effective_mode == "focused" and "analyses" not in bundle:
        analyses = {}
    else:
        analyses = indexed(bundle, "analyses", "document_id title locator")
    require(not (shells.keys() & analyses.keys()), "Shell and analysis IDs must differ")
    for row in analyses.values():
        require(docs.get(row["document_id"], {}).get("role") == "sap", f"{row['id']}: SAP document required")
    for row in shells.values():
        require(row["type"] in {"T", "F", "L"}, f"{row['id']}: type must be T, F or L")
        require(docs.get(row["document_id"], {}).get("role") == "shell", f"{row['id']}: shell document required")
        require(set(list_ids(row, "analysis_ids")) <= analyses.keys(), f"{row['id']}: unknown analysis")
    if effective_mode != "focused" and any(d["role"] == "sap" for d in docs.values()) and not analyses:
        require(isinstance(review.get("analysis_gap"), str) and review["analysis_gap"].strip(),
                "Supplied SAP needs an analysis inventory or an explicit analysis_gap")
    return review, docs, shells, analyses


def extend_checklist(bundle, checklist):
    items = list(checklist["items"])
    ids = {item["id"] for item in items}
    extras = bundle.get("extra_checks", [])
    require(isinstance(extras, list), "extra_checks: list required")
    for item in extras:
        text_fields(item, "id group target check", "extra check")
        require(item["id"].startswith("X-") and item["id"] not in ids, "Extra check needs a unique X- ID")
        require(item["target"] in {"all", "analysis", "T", "F", "L"}, "Extra check: invalid target")
        require(isinstance(item.get("sap_required"), bool), "Extra check: sap_required boolean required")
        items.append(item)
        ids.add(item["id"])
    return {**checklist, "items": items}


def plan_checks(docs, shells, analyses, checklist):
    roles = {d["role"] for d in docs.values()}
    for item in checklist["items"]:
        targets = analyses if item["target"] == "analysis" else shells
        for target_id, target in targets.items():
            if item["target"] not in {"analysis", "all", target.get("type")}:
                continue
            state, note = "review", ""
            if item["sap_required"] and "sap" not in roles:
                state, note = "not-assessable", "SAP not supplied"
            if item["id"] == "DATA-01" and not roles.intersection(COLLECTION_ROLES | {"iwrs"}):
                state, note = "not-assessable", "Collection or external data specifications not supplied"
            yield target_id, item, state, note


def validate(bundle, docs, shells, analyses, plan, *, mode=None):
    effective_mode = resolve_mode(bundle["review"], mode)
    findings = indexed(bundle, "findings", "type priority confidence comment rationale")
    targets = shells | analyses
    for fid, finding in findings.items():
        require(finding["type"] in {"omission", "inconsistency", "error", "ambiguity", "clarification", "editorial"},
                f"{fid}: invalid finding type")
        require(finding["priority"] in PRIORITIES, f"{fid}: invalid priority")
        require(finding["confidence"] in {"high", "medium", "low"}, f"{fid}: invalid confidence")
        require(finding.get("status", "Open") in TRACKING, f"{fid}: invalid tracking status")
        for field in ("author_response", "reviewer_followup"):
            require(isinstance(finding.get(field, ""), str), f"{fid}: {field} must be text")
        require(finding["priority"] != "Critical" or finding["confidence"] != "low", f"{fid}: low-confidence Critical")
        target_ids = list_ids(finding, "target_ids")
        require(target_ids and set(target_ids) <= targets.keys(), f"{fid}: invalid targets")
        evidence(finding.get("evidence"), docs, fid)
        for target_id in target_ids:
            require(any(e["doc_id"] == targets[target_id]["document_id"] for e in finding["evidence"]),
                    f"{fid}: missing evidence for {target_id}")
        if finding["priority"] == "Critical" or finding["type"] in {"inconsistency", "error"}:
            locators = {(e["doc_id"], e["locator"]) for e in finding["evidence"]}
            require(len(locators) >= 2, f"{fid}: two evidence locations required")
        if finding["type"] == "ambiguity" and finding["priority"] != "Editorial":
            text_fields(finding, "reading_a reading_b", fid)
            require(finding["reading_a"].strip().casefold() != finding["reading_b"].strip().casefold(),
                    f"{fid}: readings must differ")

    if effective_mode == "focused":
        return findings, {}

    routed = {(tid, item["id"]): state for tid, item, state, _ in plan}
    reviews = bundle.get("checks")
    require(isinstance(reviews, list), "checks: list required")
    checked, referenced = {}, set()
    for row in reviews:
        text_fields(row, "target_id item_id status note", "check")
        pair = (row["target_id"], row["item_id"])
        require(pair in routed and routed[pair] == "review", f"{pair}: inactive or automatic check")
        require(pair not in checked, f"{pair}: duplicate check")
        require(row["status"] in STATES, f"{pair}: invalid status")
        links = list_ids(row, "finding_ids")
        require(bool(links) == (row["status"] == "finding"), f"{pair}: finding links required exactly for finding status")
        if row["status"] == "pass":
            evidence(row.get("evidence"), docs, str(pair))
        for fid in links:
            require(fid in findings and pair[0] in findings[fid]["target_ids"], f"{pair}: invalid finding link {fid}")
            referenced.add((pair[0], fid))
        if pair[1] == "MAP-01" and row["status"] == "pass":
            require(any(pair[0] in s.get("analysis_ids", []) for s in shells.values()),
                    f"{pair}: passing analysis needs a mapped shell")
        checked[pair] = row
    missing = {pair for pair, state in routed.items() if state == "review"} - checked.keys()
    require(not missing, f"Missing coverage: {sorted(missing)}")
    for fid, finding in findings.items():
        require(all((target_id, fid) in referenced for target_id in finding["target_ids"]),
                f"{fid}: each target needs a linked check")
    if bundle["review"]["checklist_version"]=="0.2.0":
        for f in findings.values():
            rc.required(f, ["judgment","peer_note","recommendation"])
        nodes, rows = bundle.get("inventory"), bundle.get("comparison")
        rc.validate(nodes,rows,docs,findings,"tfl",analyses,shells)
        for (sid,item), row in checked.items():
            if item=="DATA-01" and row["status"]=="pass":
                require(any(docs[e["doc_id"]]["role"] in COLLECTION_ROLES | {"iwrs"} for e in row["evidence"]),
                        "DATA-01 pass needs cited field-level collection evidence")
                rc.require_field_support(nodes,rows,"shell",sid)
    return findings, checked


# Formatting conventions follow review-protocol; kept local for standalone installation.
def table(workbook, name, headers, rows, widths):
    sheet = workbook.create_sheet(name)
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="24445D")
    for number, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(number)].width = width
    for number, values in enumerate(rows, 2):
        for column, value in enumerate(values, 1):
            if isinstance(value, str):
                require(len(value) <= 32767 and not ILLEGAL_CHARACTERS_RE.search(value),
                        f"{name} row {number}: text cannot be represented in Excel")
            cell = sheet.cell(number, column, value)
            if isinstance(value, str):
                cell.data_type = "s"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    return sheet


def evidence_text(records, docs):
    return "\n\n".join(
        f"{docs[e['doc_id']]['title']} · v{docs[e['doc_id']]['version']} · {docs[e['doc_id']]['date']}\n"
        f"{e['locator']}\n{e['text']}\n{docs[e['doc_id']]['location']}"
        for e in records
    )


def chinese_view(bundle, docs, shells, analyses, plan, findings, checked):
    doc_ids = zh.numbers(docs, "资料")
    targets = zh.numbers(analyses, "分析")
    for kind, label in [("T", "表"), ("F", "图"), ("L", "列表")]:
        targets.update(zh.numbers((k for k, s in shells.items() if s["type"] == kind), label))
    opinions = zh.numbers(findings, "意见")
    node_ids = zh.numbers((n["id"] for n in bundle["inventory"]), "条目")
    comparison_ids = zh.numbers((r["id"] for r in bundle["comparison"]), "核对")
    kinds = {"requirement": "方案要求", "analysis": "分析", "element": "要素", "rule": "规则",
             "output": "统计输出", "clause": "条款", "field": "字段", "derivation": "衍生规则"}

    def evidence(records):
        return [dict(r, doc_id=doc_ids[r["doc_id"]]) for r in records]

    def links(record):
        return [opinions[i] for i in record.get("finding_ids", [])]

    display_findings = {opinions[k]: dict(f, id=opinions[k], priority=zh.SEVERITY[f["priority"]],
                           target_ids=[targets[t] for t in f["target_ids"]], status=zh.STATUS[f.get("status", "Open")],
                           evidence=evidence(f["evidence"])) for k, f in findings.items()}
    display_docs = {doc_ids[k]: dict(d, role=zh.ROLES[d["role"]], scope=zh.SCOPE[d["scope"]]) for k, d in docs.items()}
    display_shells = {targets[k]: dict(s, analysis_ids=[targets[i] for i in s.get("analysis_ids", [])])
                      for k, s in shells.items()}
    display_analyses = {targets[k]: a for k, a in analyses.items()}
    display_nodes = []
    for n in bundle["inventory"]:
        obj = n["object"]
        if n["side"] in {"sap", "shell"}:
            obj = targets.get(obj, obj)
        gaps = [dict(g, finding_id=opinions[g["finding_id"]]) if g.get("finding_id") else g
                for g in n.get("attribute_gaps", [])]
        display_nodes.append(dict(n, id=node_ids[n["id"]], kind=kinds[n["kind"]], object=obj,
                                  doc=doc_ids[n["doc"]], attribute_gaps=gaps))
    rows = [dict(r, id=comparison_ids[r["id"]], left=node_ids.get(r.get("left")), right=node_ids.get(r.get("right")),
                 finding_ids=links(r), searched_doc=doc_ids.get(r.get("searched_doc"), r.get("searched_doc")))
            for r in bundle["comparison"]]
    prefixes = {"MAP": "覆盖", "ANA": "分析", "DEF": "统计定义", "NOTE": "脚注",
                "DATA": "数据支持", "CONS": "跨输出", "TYPE": "专项"}
    types = {"T1": "表格01", "F1": "图形01", "F2": "图形02", "L1": "列表01"}
    extras = zh.numbers({item["id"] for _, item, _, _ in plan if item["id"].startswith("X-")}, "补充检查")
    def check_id(code):
        if code in extras:
            return extras[code]
        prefix, value = code.split("-", 1)
        return prefixes[prefix] + types.get(value, value)
    auto_notes = {"SAP not supplied": "未提供统计分析计划",
                  "Collection or external data specifications not supplied": "未提供采集或外部数据规范"}
    display_plan = [(targets[t], dict(item, id=check_id(item["id"]), check=item.get("check_zh", item["check"])),
                     zh.COVERAGE.get(state, state), auto_notes.get(note, note)) for t, item, state, note in plan]
    display_checks = {(targets[t], check_id(i)): dict(r, status=zh.COVERAGE[r["status"]], finding_ids=links(r),
                      evidence=evidence(r.get("evidence", []))) for (t, i), r in checked.items()}
    return (display_docs, display_shells, display_analyses, display_plan, display_findings,
            display_checks, display_nodes, rows)


def build(bundle, checklist, review, docs, shells, analyses, plan, findings, checked, details=False, *, mode=None):
    effective_mode = resolve_mode(review, mode)
    if effective_mode == "focused":
        wb = Workbook()
        wb.remove(wb.active)
        doc_ids = zh.numbers(docs, "资料")
        opinions = zh.numbers(findings, "意见")
        target_labels = {}
        for tid, s in shells.items():
            target_labels[tid] = f"{s['locator']} · {s['title']}"
        for aid, a in analyses.items():
            target_labels[aid] = f"{a['locator']} · {a['title']}"
        overview = [
            ["审核", review["title"]],
            ["日期", review["date"]],
            ["审阅模式", "快速审阅（focused）— 仅输出已识别核心问题与定位证据，未执行全量检查项逐表覆盖及跨文件全清单留痕。"],
            ["检查表", review["checklist_version"]],
            ["研究类型与分析目标", review["study_context"]],
            ["范围", review["scope"]],
            ["待补材料与影响", review["limitations"]],
        ]
        overview.extend([f"{doc_ids[k]} · {zh.ROLES.get(d['role'], d['role'])}", f"{d['title']} · v{d['version']} · {d['date']}"]
                        for k, d in docs.items())
        summary = table(wb, "审核概览", ["项目", "内容"], overview, [27, 95])
        for column, labels in [("C", zh.SEVERITY.values()), ("G", zh.STATUS.values())]:
            for label in labels:
                summary.append([label, f'=COUNTIF(审阅意见!${column}:${column},"{label}")'])

        comment_rows = []
        for fid, f in findings.items():
            rationale = f["rationale"]
            if f.get("reading_a"):
                rationale = f"解释一：{f['reading_a']}\n解释二：{f['reading_b']}\n{rationale}"
            if f.get("recommendation") and f["recommendation"] not in f["comment"]:
                rationale = f"{rationale}\n修改建议：{f['recommendation']}"
            comment_rows.append([
                opinions[fid],
                "\n".join(target_labels.get(t, t) for t in f["target_ids"]),
                zh.SEVERITY[f["priority"]],
                f["comment"],
                rationale,
                evidence_text(f["evidence"], docs),
                zh.STATUS[f.get("status", "Open")],
                f.get("author_response", ""),
                f.get("reviewer_followup", ""),
            ])
        comments = table(
            wb, "审阅意见",
            ["意见编号", "样表／分析", "级别", "具体问题分析", "理由与修改建议", "位置、证据与来源", "状态", "作者回复", "复核意见"],
            comment_rows, [12, 28, 13, 46, 46, 58, 14, 26, 26],
        )
        choices = DataValidation(type="list", formula1='"' + ",".join(zh.STATUS.values()) + '"')
        choices.showErrorMessage = True
        comments.add_data_validation(choices)
        choices.add(f"G2:G{max(200, comments.max_row + 200)}")
        comments.freeze_panes = "C2"
        sev_colors = {"严重": "F4B6AF", "主要": "FAD7A0", "次要": "F9EAC2", "编辑性": "DFE9F2", "待确认": "E8EEF5"}
        for idx in range(2, comments.max_row + 1):
            label = comments.cell(idx, 3).value
            if label in sev_colors:
                comments.cell(idx, 3).fill = PatternFill("solid", fgColor=sev_colors[label])
        return wb

    current = review["checklist_version"] == "0.2.0"
    if current:
        panels = rc.enabled("tfl", {d["role"] for d in docs.values()})
        docs, shells, analyses, plan, findings, checked, nodes, comparisons = chinese_view(
            bundle, docs, shells, analyses, list(plan), findings, checked)
    summary_title = "审核概览" if current else "Overview"
    comments_title = "审阅意见" if current else "Comments"
    priorities = zh.SEVERITY.values() if current else zh.SEVERITY.keys()
    statuses = zh.STATUS.values() if current else TRACKING
    wb = Workbook()
    wb.remove(wb.active)
    overview = [
        ["审核", review["title"]], ["日期", review["date"]], ["检查表", review["checklist_version"]],
        ["研究类型与分析目标", review["study_context"]],
        ["范围", review["scope"]], ["待补材料与影响", review["limitations"]],
    ]
    overview.extend([f"文件 · {key}", f"{d['title']} · {d['role']} · v{d['version']} · {d['date']}"]
                    for key, d in docs.items())
    if review.get("analysis_gap"):
        overview.append(["SAP 分析清单缺口", review["analysis_gap"]])
    summary = table(wb, summary_title, ["项目", "内容"], overview, [27, 95])
    for column, labels in [("C", priorities), ("G", statuses)]:
        for label in labels:
            summary.append([label, f'=COUNTIF({comments_title}!${column}:${column},"{label}")'])

    comment_rows = []
    for fid, finding in findings.items():
        rationale = finding["rationale"]
        if finding.get("reading_a"):
            a, b = ("解释一", "解释二") if current else ("A", "B")
            rationale = f"{a}. {finding['reading_a']}\n{b}. {finding['reading_b']}\n{rationale}"
        comment_rows.append([
            fid, ", ".join(finding["target_ids"]), finding["priority"], finding["comment"],
            rationale, evidence_text(finding["evidence"], docs), finding.get("status", "Open"),
            finding.get("author_response", ""), finding.get("reviewer_followup", ""),
        ])
    comments = table(wb, comments_title,
                     ["意见编号" if current else "ID", "样表／分析" if current else "Shell／分析", "级别", "作者批注", "理由", "位置、证据与来源", "状态", "作者回复", "复核意见"],
                     comment_rows, [12, 24, 15, 46, 45, 60, 15, 28, 28])
    choices = DataValidation(type="list", formula1='"' + ",".join(statuses) + '"')
    choices.showErrorMessage = True
    comments.add_data_validation(choices)
    choices.add(f"G2:G{max(200, comments.max_row + 200)}")
    comments.freeze_panes = "C2"

    groups, detail_rows = {}, []
    targets = shells | analyses
    for tid, item, state, note in plan:
        row = checked.get((tid, item["id"]), {"status": state, "note": note, "finding_ids": []})
        key = (tid, item["group"])
        groups.setdefault(key, []).append(row)
        detail_rows.append([
            tid, item["id"], item["check"], row["status"], row["note"],
            evidence_text(row.get("evidence", []), docs), ", ".join(row.get("finding_ids", [])),
        ])
    mapping = []
    for (tid, group), rows in groups.items():
        target = targets[tid]
        associated = [sid for sid, shell in shells.items() if tid in shell.get("analysis_ids", [])] if tid in analyses else target.get("analysis_ids", [])
        counts = Counter(row["status"] for row in rows)
        findings_here = sorted({fid for row in rows for fid in row.get("finding_ids", [])})
        mapping.append([
            tid, f"{target['title']}\n{target['locator']}", ", ".join(associated), group,
            "; ".join(f"{state} {count}" for state, count in sorted(counts.items())),
            "\n".join(dict.fromkeys(row["note"] for row in rows)), ", ".join(findings_here),
        ])
    table(wb, "分析与样表对照" if current else "SAP-TFL Crosswalk",
          ["对象编号" if current else "对象 ID", "分析／输出及位置", "对应样表／分析" if current else "对应 Shell／分析",
           "检查组", "覆盖结论", "说明", "意见编号" if current else "批注 ID"],
          mapping, [20, 42, 25, 22, 28, 64, 18])
    if details:
        table(wb, "检查项明细" if current else "Check Details", ["对象", "检查项", "检查内容", "结论", "说明", "证据", "意见编号" if current else "批注"],
              detail_rows, [20, 17, 65, 22, 55, 60, 18])
    if current:
        comments["D1"]="具体问题分析"
        rc.add_opinions(comments,findings.values(),"id",with_fix=True)
        for key,d in docs.items():
            rc.literal(summary,[key," · ".join(filter(None,[d.get("scope"),d.get("inventory_gap")]))])
        rc.render(wb,summary,panels,nodes,comparisons,docs)
    return wb


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "check", "build"))
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--mode", choices=["full", "focused"], default=None,
                        help="Override review mode (defaults to review.review_mode or full)")
    args = parser.parse_args(argv)
    try:
        checklist = yaml.safe_load(CHECKLIST.read_text(encoding="utf-8"))
        bundle = json.loads(args.input.read_text(encoding="utf-8-sig"))
        checklist = extend_checklist(bundle, checklist)
        review, docs, shells, analyses = intake(bundle, checklist, mode=args.mode)
        effective_mode = resolve_mode(review, args.mode)
        plan = list(plan_checks(docs, shells, analyses, checklist))
        if args.command == "plan":
            for tid, item, state, note in plan:
                print(f"{tid}\t{item['id']}\t{state}\t{note}")
            return 0
        findings, checked = validate(bundle, docs, shells, analyses, plan, mode=effective_mode)
        if args.command == "check":
            print(f"Validated ({effective_mode}) {len(shells)} shells, {len(analyses)} analyses and {len(findings)} comments")
            return 0
        require(args.out is not None and args.out.suffix.lower() == ".xlsx", "build needs --out file.xlsx")
        wb = build(bundle, checklist, review, docs, shells, analyses, plan, findings, checked, args.details, mode=effective_mode)
        with io.BytesIO() as buffer:
            wb.save(buffer)
            with args.out.open("xb") as output:
                try:
                    output.write(buffer.getbuffer())
                    output.flush()
                except OSError:
                    output.close()
                    args.out.unlink()
                    raise
        print(f"Created {args.out}")
        return 0
    except (ValueError, OSError) as error:
        parser.exit(2, f"error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
