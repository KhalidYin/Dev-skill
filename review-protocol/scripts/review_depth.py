"""Sentence-level evidence and four-sheet review. Packaged with each standalone skill."""
import re
from collections import Counter, defaultdict

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink

TOPICS = ("终点", "估计目标与伴发事件", "分析集", "随机化", "盲法", "统计方法与假设", "缺失与敏感性", "样本量与决策")
ANALYSIS_TOPICS = set(TOPICS) - {"随机化", "盲法", "样本量与决策"}
JUDGMENTS = {"一致", "合理简写", "歧义", "冲突", "遗漏", "方法错配", "不适用", "材料不足"}
DEFECTS = {"歧义", "冲突", "遗漏", "方法错配"}
ACTIONS = {"补充", "调整", "删除或合并", "保留", "无法判断", "不适用"}
SENTENCE_FIELDS = "id scope topic locator quote meaning context_locator context result rationale".split()
PEER_FIELDS = "id scope topic local action rationale".split()


def required_text(row, names):
    for key in names:
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError(f"{row.get('id', 'record')}: missing {key}")


def validate_passages(passages, sentences):
    if not isinstance(passages, list) or not passages:
        raise ValueError("register the original in-scope passages before reviewing them")
    extracted = {}
    for p in passages:
        required_text(p, ["id", "locator", "text"])
        if p["id"] in extracted:
            raise ValueError("duplicate passage ID")
        extracted[p["id"]] = [p["text"], bytearray(len(p["text"]))]
    for r in sentences:
        pid = r.get("passage_id")
        if not pid and r["result"] in {"遗漏", "不适用", "材料不足"}:
            continue
        if pid not in extracted:
            raise ValueError(f"{r['id']}: supply a registered passage_id")
        original, covered = extracted[pid]
        needle = r["quote"]
        if re.search(r"[。！？!?]\s*[^”’」』\s]", needle):
            raise ValueError(f"{r['id']}: interpret each sentence separately")
        starts = [m.start() for m in re.finditer(re.escape(needle), original)]
        if len(starts) != 1:
            raise ValueError(f"{r['id']}: quote must match uniquely in the registered passage")
        start = starts[0]
        covered[start:start + len(needle)] = bytes([1]) * len(needle)
        if r.get("term") and r["term"] not in needle:
            raise ValueError("focus term must occur in quote")
    for pid, (original, covered) in extracted.items():
        for offset, char in enumerate(original):
            if (char.isalnum() or char in "<>≤≥=±+-/%") and not covered[offset]:
                raise ValueError(f"{pid}: uncovered source text at character {offset + 1}")


def validate_depth(sentences, peers, units, analyses, findings, passages, require_peer_coverage=True):
    """Require an explicit disposition per study part and per analysis."""
    expected = {(u, topic) for u in units for topic in TOPICS if not analyses or topic not in ANALYSIS_TOPICS}
    expected.update((a, topic) for a in analyses for topic in ANALYSIS_TOPICS)
    scope_ids = set(units) | set(analyses)
    linked = set()
    ambiguity_links = set()
    synopsis = set()
    for rows, fields, is_peer in [(sentences, SENTENCE_FIELDS, False), (peers, PEER_FIELDS, True)]:
        if not isinstance(rows, list):
            raise ValueError("sentence and peer records must be lists")
        seen, ids = set(), set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("expected evidence object")
            required_text(row, fields)
            if row["id"] in ids or row["scope"] not in scope_ids:
                raise ValueError(f"duplicate ID or unknown scope: {row['id']}")
            ids.add(row["id"])
            seen.add((row["scope"], row["topic"]))
            links = row.get("finding_ids", [])
            if not isinstance(links, list) or not all(isinstance(i, str) and i in findings for i in links):
                raise ValueError(f"{row['id']}: invalid finding_ids")
            if is_peer:
                action = row["action"]
                if action not in ACTIONS:
                    raise ValueError(f"unknown peer action {action}")
                if action not in {"无法判断", "不适用"}:
                    required_text(row, ["study", "version", "source", "locator", "setting", "fit"])
                    if not row["source"].startswith(("https://", "http://")):
                        raise ValueError("peer source requires a direct URL")
                elif action == "无法判断":
                    required_text(row, ["search"])
                if action in {"补充", "调整", "删除或合并"} and not links:
                    raise ValueError("actionable peer decision needs a linked opinion")
            else:
                if row.get("synopsis") or row.get("synopsis_locator"):
                    required_text(row, ["synopsis", "synopsis_locator"])
                    synopsis.add((row["scope"], row["topic"]))
                result = row["result"]
                if result in {"不适用", "材料不足"}:
                    synopsis.add((row["scope"], row["topic"]))
                if result not in JUDGMENTS or (result in DEFECTS and not links):
                    raise ValueError(f"{row['id']}: invalid judgment or missing finding")
                if result == "歧义":
                    ambiguity_links.update(links)
                    required_text(row, ["reading_a", "reading_b"])
                    if row["reading_a"].strip().casefold() == row["reading_b"].strip().casefold():
                        raise ValueError("ambiguity needs distinct readings")
                linked.update(links)
        missing = expected - seen
        if missing and (not is_peer or require_peer_coverage):
            raise ValueError(f"{'peer' if is_peer else 'sentence'} coverage missing: {sorted(missing)}")
    if expected - synopsis:
        raise ValueError(f"missing synopsis comparison: {sorted(expected - synopsis)}")
    validate_passages(passages, sentences)
    for fid, finding in findings.items():
        if finding.get("type") == "ambiguity" and finding.get("severity") != "Editorial" and fid not in ambiguity_links:
            raise ValueError(f"{fid}: material ambiguity needs a linked two-reading record")
    if set(findings) - linked:
        raise ValueError(f"findings missing sentence evidence: {sorted(set(findings) - linked)}")


def sheet(wb, title, headers, widths, rows):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for col, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(col)].width = width
        cell = ws.cell(1, col)
        cell.fill = PatternFill("solid", fgColor="23445E")
        cell.font = Font(bold=True, color="FFFFFF")
    for row_no, row in enumerate(rows, 2):
        for col, value in enumerate(row, 1):
            if isinstance(value, str) and (len(value) > 32767 or ILLEGAL_CHARACTERS_RE.search(value)):
                raise ValueError(f"{title} row {row_no}: invalid Excel text")
            cell = ws.cell(row_no, col, value)
            if isinstance(value, str):
                cell.data_type = "s"
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    return ws


def join(*parts):
    return "\n".join(str(p) for p in parts if p)


def workbook(overview, comments, sentences, peers, extra_rows, statuses, *, severity_labels=None):
    localized = severity_labels is not None
    peer_title = "同类研究对照" if localized else "Peer study 对照"
    wb = Workbook()
    wb.remove(wb.active)
    summary = sheet(wb, "审核概览", ["项目", "说明"], [26, 88], overview)
    by_id = defaultdict(list)
    for index, row in enumerate(sentences, 2):
        for fid in row.get("finding_ids", []):
            by_id[fid].append((index, row))
    def opinion_rows():
        for fid, severity, excerpt, impact, fix, source, status, reply in comments:
            related = by_id[fid]
            modules = list(dict.fromkeys(row["topic"] for _, row in related))
            readings = [join(("解释一 · " if localized else "A. ") + r["reading_a"],
                             ("解释二 · " if localized else "B. ") + r["reading_b"])
                        for _, r in related if r["result"] == "歧义"]
            explanation = join(*dict.fromkeys(readings + [impact]))
            yield [fid, "、".join(modules), severity, excerpt, explanation, fix, source, status, reply]
    opinions = sheet(wb, "审阅意见", ["编号","模块","级别","原句及位置","解析与影响","修改意见","依据与对照","状态","回复与复核"],
                     [13,22,14,48,49,48,49,15,36], opinion_rows())
    opinions.freeze_panes = "D2"
    dv = DataValidation(type="list", formula1='"' + ",".join(statuses) + '"', showErrorMessage=True)
    opinions.add_data_validation(dv)
    dv.add(f"H2:H{max(500, opinions.max_row)}")
    for result, count in Counter(row["result"] for row in sentences).items():
        summary.append(["原句审核 · " + result, count])
    for priority in ("Critical", "Major", "Minor", "Editorial"):
        label = severity_labels[priority] if localized else priority
        summary.append([label, f'=COUNTIF(审阅意见!$C:$C,"{label}")'])
    for status in statuses:
        summary.append([status, f'=COUNTIF(审阅意见!$H:$H,"{status}")'])
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont
    accent = InlineFont(b=True, color="9C381B")
    for idx in range(2, opinions.max_row + 1):
        cell = opinions.cell(idx, 1)
        lines = by_id[cell.value]
        peer_rows = [str(i) for i,r in enumerate(peers, 2) if cell.value in r.get("finding_ids", [])]
        if peer_rows:
            ref = opinions.cell(idx,7)
            ref.value = join(ref.value, peer_title + " " + "、".join(peer_rows) + " 行")
            ref.data_type = "s"
            ref.hyperlink = Hyperlink(ref=ref.coordinate, location=f"'{peer_title}'!A{peer_rows[0]}")
        if lines:
            excerpt = opinions.cell(idx,4)
            term = next((r["term"] for _,r in lines if r.get("term") and r["term"] in excerpt.value), "")
            if term:
                left, _, right = excerpt.value.partition(term)
                excerpt.value = CellRichText(left, TextBlock(accent,term),right)
            cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'原句与全文对照'!A{lines[0][0]}")
            cell.style = "Hyperlink"
    def evidence_rows():
        for r in sentences:
            yield [r["id"],r["scope"],r["topic"],join(r["locator"], r["quote"]),r["meaning"],
                   join(r.get("synopsis_locator"), r.get("synopsis"), r["context_locator"],r["context"]),r["result"],
                   join(r.get("reading_a"),r.get("reading_b"),r["rationale"]),", ".join(r.get("finding_ids", []))]
        yield from extra_rows
    evidence = sheet(wb,"原句与全文对照",["编号","研究部分／分析","模块","原句及位置","统计含义","摘要／上下文及位置","判定","解释与后果","意见编号"],
                     [15,20,22,49,45,52,19,48,16],evidence_rows())
    for i, record in enumerate(sentences, 2):
        term = record.get("term")
        if term and term in record["quote"]:
            left, _, right = record["quote"].partition(term)
            evidence.cell(i,4).value = CellRichText(record["locator"] + "\n" + left, TextBlock(accent,term),right)
    peer = sheet(wb,peer_title,["编号","研究部分／分析","模块","本研究设置及位置","同类研究设置","来源、版本与章节","可比性与限制","取舍","理由／检索记录","意见编号"],
          [14,20,22,48,45,52,43,15,46,16],
          ([r["id"],r["scope"],r["topic"],r["local"],r.get("setting"),join(r.get("study"),r.get("version"),r.get("locator"),r.get("source")),
            r.get("fit"),r["action"],join(r["rationale"],r.get("search")),", ".join(r.get("finding_ids", []))] for r in peers))
    for i, record in enumerate(peers, 2):
        if record.get("source", "").startswith(("https://","http://")):
            peer.cell(i,6).hyperlink = record["source"]
    targets = {opinions.cell(i,1).value:i for i in range(2, opinions.max_row+1)}
    colors = {"Critical": "F4B6AF", "Major": "FAD7A0", "Minor": "F9EAC2", "Editorial": "DFE9F2"}
    if localized:
        colors = {severity_labels[key]: value for key, value in colors.items()}
    for row in opinions.iter_rows(min_row=2,max_col=3):
        priority = row[2]
        if priority.value in colors:
            priority.fill = PatternFill("solid", fgColor=colors[priority.value])
    for tab in (peer, evidence):
        for idx in range(2,tab.max_row+1):
            cell = tab.cell(idx,tab.max_column)
            first = str(cell.value or "").split(",")[0].strip()
            if first in targets:
                cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'审阅意见'!A{targets[first]}")
                cell.style = "Hyperlink"
    return wb
