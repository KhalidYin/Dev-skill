"""Build evidence comparisons from independently inventoried source and target items."""
from collections import Counter, defaultdict

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.utils import get_column_letter

PS = "方案–SAP一致性与遗漏"
ST = "SAP–TFL一致性与遗漏"
UP = "依据条款落实"
DA = "数据需求与采集支持"
DB = "采集字段与分析去向"
PANELS = (PS, ST, UP, DA, DB)
EXTRA_ROLES = {"iwrs", "coding-spec", "template", "agency", "dmp", "collection-spec", "external-spec", "adam-spec"}
ROLES = {
    "protocol": {"protocol", "protocol-amendment"}, "sap": {"sap"}, "shell": {"shell", "tfl_shells"},
    "basis": {"iwrs","coding-spec","template","agency","dmp","dmc_charter","charter","sponsor_sop","convention"},
    "field": {"crf","collection-spec","external-spec","iwrs"}, "adam": {"adam-spec"}
}
KINDS = {"protocol":{"requirement"}, "sap":{"analysis","element","rule"}, "shell":{"output","element"},
         "basis":{"clause"}, "field":{"field"}, "adam":{"derivation"}}
ESTIMAND = {"目标人群", "治疗条件", "变量", "群体层面汇总", "伴发事件策略"}
RESULTS = ("已定位输出","一致","合理细化","合理新增","无影响","整项缺失","部分遗漏","规则冲突","额外项待判","材料不足","一致但受上游影响")
DEFECTS = {"整项缺失","部分遗漏","规则冲突","额外项待判","一致但受上游影响"}
NODE_FIELDS = "id side kind doc object topic locator text".split()
ROW_FIELDS = "id panel topic result reason action".split()


def require(test, msg):
    if not test:
        raise ValueError(msg)


def required(row, fields):
    require(isinstance(row,dict), "expected record")
    for k in fields:
        require(isinstance(row.get(k),str) and row[k].strip(), f"{row.get('id','record')}: missing {k}")


def panel_pairs(panel):
    return {PS:({"protocol"},{"sap"}), ST:({"sap"},{"shell"}), UP:({"basis"},{"sap","shell"}),
            DA:({"sap","shell","adam"},{"field","adam"}), DB:({"field"},{"sap","shell","adam"})}[panel]


def enabled(mode, roles):
    has_shell = bool(roles & ROLES["shell"])
    has_protocol = bool(roles & ROLES["protocol"])
    return [p for p in PANELS if (p != PS or mode=="sap" or has_protocol)
            and (p != ST or mode=="tfl" or has_shell)]


def validate(nodes, rows, docs, findings, mode, analysis_ids, shell_ids=()):
    roles = {d["role"] for d in docs.values()}
    panels = enabled(mode,roles)
    require(isinstance(nodes,list) and isinstance(rows,list), "inventory and comparisons lists required")
    items = {}
    objects = defaultdict(set)
    for n in nodes:
        required(n,NODE_FIELDS)
        k,side = n["id"],n["side"]
        require(k not in items and side in ROLES and n["kind"] in KINDS[side],f"{k}: duplicate ID or invalid item kind")
        require(docs.get(n["doc"],{}).get("role") in ROLES[side],f"{k}: document role mismatch")
        require(docs[n["doc"]].get("scope") != "unavailable", f"{k}: source evidence unavailable")
        items[k] = n
        objects[side,n["kind"]].add(n["object"])
    require(objects["sap","analysis"] == set(analysis_ids),"SAP analysis inventory differs from registered analyses")
    if mode=="tfl":
        require(objects["shell","output"] == set(shell_ids),"shell inventory differs from supplied shells")
    for side,parent in [("sap","analysis"),("shell","output")]:
        require(objects[side,parent] == objects[side,"element"],f"{side}: register elements for every analysis/output")
    for doc,d in docs.items():
        require(d.get("scope") in {"full","excerpt","unavailable"},f"{doc}: state source scope")
        if d["role"] in set.union(*ROLES.values()):
            require(any(n["doc"]==doc for n in nodes) or bool(d.get("inventory_gap","").strip()),
                    f"{doc}: extract applicable requirements/fields or document the inventory gap")
    basis_checks = set()
    for n in nodes:
        if n["side"] == "basis":
            require(n.get("destination") in {"sap","shell","both"}, f"{n['id']}: identify applicable destination(s)")
            for side in ({"sap","shell"} if n["destination"] == "both" else {n["destination"]}):
                basis_checks.add((n["id"], side))
        if n["kind"] == "analysis":
            require(n.get("target") in {"estimand", "decision", "descriptive", "unknown"},
                    f"{n['id']}: classify the analysis target")
    expected = set()
    for n in nodes:
        side,kind,k = n["side"],n["kind"],n["id"]
        if PS in panels and side in {"protocol","sap"}:
            expected.add((PS,k))
        if ST in panels and side in {"sap","shell"}:
            expected.add((ST,k))
        if side=="basis":
            expected.add((UP,k))
        use = n.get("data_use","")
        if kind=="element":
            require(use in {"required","none"},f"{k}: state whether data inputs are required")
            if use=="required":
                expected.add((DA,k))
        if side=="adam":
            expected.add((DA,k))
        if side=="field":
            expected.add((DB,k))
    seen, ids, roots = set(), set(), defaultdict(set)
    inherited = []
    parent_pairs, element_pairs = set(), set()
    for r in rows:
        required(r,ROW_FIELDS)
        p,res,k = r["panel"],r["result"],r["id"]
        require(p in panels and res in RESULTS and k not in ids,f"{k}: invalid comparison")
        ids.add(k)
        left,right = r.get("left",""),r.get("right","")
        a,b = panel_pairs(p)
        require(left or right,f"{k}: needs an inventory item")
        for ref,allowed in [(left,a),(right,b)]:
            if ref:
                require(ref in items and items[ref]["side"] in allowed,f"{k}: wrong comparison endpoint {ref}")
                seen.add((p,ref))
        if p == UP and left:
            destination = items[right]["side"] if right else r.get("destination")
            require(destination in {"sap","shell"}, f"{k}: identify the checked destination")
            basis_checks.discard((left, destination))
        if p==DA and left and right and items[left]["side"]=="adam":
            require(items[right]["side"]=="field", f"{k}: trace derived values to original collected inputs")
        if left and right and p==ST:
            require((items[left]["kind"]=="analysis") == (items[right]["kind"]=="output"),
                    f"{k}: compare analysis to output and element to element")
            pair = (items[left]["object"], items[right]["object"])
            if items[left]["kind"] == "analysis":
                parent_pairs.add(pair)
                require(res == "已定位输出", f"{k}: use 已定位输出 for an analysis-to-output link; judge the elements separately")
            elif items[left]["kind"] == "element":
                element_pairs.add(pair)
        if res == "已定位输出":
            require(p == ST and left and right and items[left]["kind"] == "analysis",
                    f"{k}: output located requires an analysis/output pair")
        if res == "无影响":
            require(p in {UP, DB} and left, f"{k}: use 无影响 for a justified clause or collected-field disposition")
        if res in {"一致","合理细化","规则冲突","一致但受上游影响"}:
            require(left and right, f"{k}: conclusion needs both sources")
        if res in {"整项缺失","部分遗漏"}:
            require(left and not right,f"{k}: absence needs upstream item and empty downstream side")
            if p==ST:
                require((res=="整项缺失") == (items[left]["kind"]=="analysis"), f"{k}: distinguish missing output and element")
        if res in {"额外项待判","合理新增"}:
            require(right and not left, f"{k}: additional item must originate downstream")
        if not left or not right:
            required(r,["searched"])
            if res in {"整项缺失","部分遗漏","额外项待判","合理新增"}:
                required(r,["searched_doc"])
                search_roles = set.union(*(ROLES[x] for x in (b if left else a)))
                d=docs.get(r["searched_doc"],{})
                require(d.get("role") in search_roles and d.get("scope")=="full" and not d.get("inventory_gap") and
                        (p != UP or not left or d.get("role") in ROLES[destination]),
                        f"{k}: absence requires a complete comparator; otherwise use 材料不足")
        links=r.get("finding_ids",[])
        require(isinstance(links,list) and all(x in findings for x in links),f"{k}: invalid finding link")
        if res in DEFECTS:
            require(links,f"{k}: link the issue")
            targets = {items[ref]["object"] for ref in (left,right) if ref and items[ref]["side"] in {"sap","shell"}}
            if mode == "tfl" and p == ST and res == "部分遗漏" and isinstance(shell_ids,dict):
                targets.update(sid for sid,shell in shell_ids.items()
                               if items[left]["object"] in shell.get("analysis_ids", []))
            if mode == "tfl" and targets and res != "一致但受上游影响":
                require(all(targets.intersection(findings[fid]["target_ids"]) for fid in links),
                        f"{k}: link a finding for the affected analysis or shell")
            if res=="一致但受上游影响":
                require(p==ST,f"{k}: inherited issue belongs to SAP–TFL")
                inherited.append((left,links))
            elif p in {PS,UP} and right:
                roots[right].update(links)
    require(not expected-seen,f"unreviewed inventory items: {sorted(expected-seen)}")
    require(not basis_checks, f"unreviewed basis destinations: {sorted(basis_checks)}")
    require(element_pairs <= parent_pairs, "element match without corresponding analysis/output")
    if mode == "tfl" and isinstance(shell_ids, dict):
        declared = {(aid, sid) for sid, shell in shell_ids.items() for aid in shell.get("analysis_ids", [])}
        require(declared == parent_pairs, "analysis/output comparisons differ from shell analysis_ids")
    for n in nodes:
        if n.get("target") == "estimand":
            topics = {item["topic"] for item in nodes if item["side"] == "sap" and
                      item["kind"] == "element" and item["object"] == n["object"]}
            missing = n.get("attribute_gaps", [])
            require(isinstance(missing,list), f"{n['id']}: attribute_gaps must be a list")
            for gap in missing:
                required(gap, ["topic","reason","searched","result"])
                require(gap["topic"] in ESTIMAND and gap["result"] in {"材料不足","部分遗漏"}, "invalid estimand gap")
                if gap["result"] == "部分遗漏":
                    require(docs[n["doc"]]["scope"] == "full" and gap.get("finding_id") in findings,
                            "omitted estimand attribute needs full SAP and linked finding")
            require(ESTIMAND <= topics | {g["topic"] for g in missing},
                    f"{n['object']}: assess each of the five estimand attributes, documenting missing evidence")
    for ref,links in inherited:
        require(set(links)<=roots[ref],f"{ref}: reference the same upstream issue ID")
    return panels


def literal(ws, values):
    for value in values:
        if isinstance(value,str):
            require(len(value)<=32767 and not ILLEGAL_CHARACTERS_RE.search(value),"invalid Excel evidence text")
    ws.append(values)
    for cell in ws[ws.max_row]:
        if isinstance(cell.value,str):
            cell.data_type="s"
        cell.alignment=Alignment(wrap_text=True,vertical="top")


def render(wb, summary, panels, nodes, rows, docs):
    items={r["id"]:r for r in nodes}
    def label(key):
        if not key:
            return ""
        n=items[key]
        d=docs[n["doc"]]
        return f"{n['id']} · {n['object']} · {n['kind']}\n{d['title']} v{d['version']} · {n['locator']}\n{n['text']}"
    for n in nodes:
        for gap in n.get("attribute_gaps", []):
            literal(summary, [n["object"] + " · " + gap["topic"], " · ".join(filter(None, [
                gap["result"], gap["searched"], gap["reason"], gap.get("finding_id")]))])
    comments = wb["审阅意见"] if "审阅意见" in wb else wb["Comments"]
    opinion_rows = {comments.cell(i, 1).value: i for i in range(2, comments.max_row + 1)}
    for panel in panels:
        ws=wb.create_sheet(panel)
        headers=["编号","核查事项","上游原文／位置","下游原文／位置","对照结果","缺口或差异","处理建议","已查文件与范围","意见编号"]
        literal(ws,headers)
        for cell in ws[1]:
            cell.font=Font(b=True,color="FFFFFF")
            cell.fill=PatternFill("solid",fgColor="24445D")
        relevant=[r for r in rows if r["panel"]==panel]
        for r in relevant:
            literal(ws,[r["id"],r["topic"],label(r.get("left")),label(r.get("right")),r["result"],r["reason"],r["action"],
                        "\n".join(filter(None,[r.get("searched_doc"),r.get("searched")])),", ".join(r.get("finding_ids",[]))])
            links = r.get("finding_ids", [])
            if len(links) == 1:
                cell = ws.cell(ws.max_row, 9)
                cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'{comments.title}'!A{opinion_rows[links[0]]}")
                cell.font = Font(color="0563A1", underline="single")
        if not relevant:
            literal(ws,["","未登记可对照条目","","","未评估","适用范围和所缺材料见审核概览。"])
        counts=Counter(r["result"] for r in relevant)
        literal(summary,[panel,"；".join(f"{s} {counts[s]}" for s in RESULTS if s in DEFECTS or s=="材料不足")
                         if relevant else "未评估 · 无适用记录"])
        cell = summary.cell(summary.max_row, 1)
        cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"\'{panel}\'!A1")
        for i,w in enumerate([14,24,49,49,21,44,44,36,18],1):
            ws.column_dimensions[get_column_letter(i)].width=w
        ws.freeze_panes="C2"
        ws.auto_filter.ref=ws.dimensions
    summary.auto_filter.ref=summary.dimensions


def require_field_support(nodes,rows,side,object_id=None):
    required_ids={n["id"] for n in nodes if n["side"]==side and n.get("data_use")=="required"
                  and (object_id is None or n["object"]==object_id)}
    by_left=defaultdict(list)
    items={n["id"]:n for n in nodes}
    for r in rows:
        if r["panel"]==DA:
            by_left[r.get("left")].append(r)
    require(required_ids,"a data-support pass requires registered variables")
    def supported(key):
        return bool(by_left[key]) and all(r["result"] in {"一致","合理细化"} and
                (items[r["right"]]["side"]=="field" or supported(r["right"])) for r in by_left[key])
    require(all(supported(key) for key in required_ids),"data-support pass needs field evidence for each variable")


def add_opinions(ws,findings,id_field,with_fix=False):
    lookup={f[id_field]:f for f in findings}
    columns=[("审阅判断","judgment"),("同类参照及适用性","peer_note")]
    if with_fix:
        columns.insert(1,("修改意见","recommendation"))
    start=ws.max_column+1
    for col,(title,key) in enumerate(columns,start):
        header=ws.cell(1,col,title)
        header.font=Font(b=True,color="FFFFFF")
        header.fill=PatternFill("solid",fgColor="24445D")
        ws.column_dimensions[get_column_letter(col)].width=48
        for i in range(2,ws.max_row+1):
            fid=ws.cell(i,1).value
            if fid in lookup:
                value=lookup[fid][key]
                require(len(value)<=32767 and not ILLEGAL_CHARACTERS_RE.search(value),"invalid finding text")
                cell=ws.cell(i,col,value)
                cell.data_type="s"
                cell.alignment=Alignment(wrap_text=True,vertical="top")
    ws.auto_filter.ref=ws.dimensions
