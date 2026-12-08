#!/usr/bin/env python3
"""Insert TFL shell review findings as Word comments into a COPY of the shell .docx.

Run only after the user has explicitly confirmed docx output. The script
requires --confirmed, validates the review JSON bundle first, never modifies
the input file, refuses to overwrite an existing output file, and writes
natural same-day review timestamps (09:00 local to current local time, never
in the future) aligned in UTC across w:date and w16cex:dateUtc.

Usage:
  annotate_docx.py --input review.json --shell SHELLS.docx --out SHELLS_reviewed.docx --confirmed
      [--min-priority all] [--author "Khalid Yin"] [--initials KY] [--style sponsor]
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import random
import re
import sys
import zipfile
from pathlib import Path

import importlib.util
from lxml import etree
import yaml

_BUILDER_PATH = Path(__file__).resolve().parent / "build_issue_log.py"
_BUILDER_SPEC = importlib.util.spec_from_file_location("_review_tfl_shell_build_issue_log", _BUILDER_PATH)
builder = importlib.util.module_from_spec(_BUILDER_SPEC)
assert _BUILDER_SPEC and _BUILDER_SPEC.loader
_BUILDER_SPEC.loader.exec_module(builder)

RANK = {"Critical": 0, "Major": 1, "Minor": 2, "Editorial": 3, "Query": 4, "all": 5}
STYLES = ("sponsor", "structured")
OUTPUT_HEADING = re.compile(
    r"^\s*(?:table|figure|listing|表|图|列表)\s*\d+(?:\.\d+)*\b",
    re.IGNORECASE,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
W16CID_NS = "http://schemas.microsoft.com/office/word/2016/wordml/cid"
W16CEX_NS = "http://schemas.microsoft.com/office/word/2018/wordml/cex"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

COMMENTS_IDS_REL_TYPE = "http://schemas.microsoft.com/office/2016/09/relationships/commentsIds"
COMMENTS_EXTENSIBLE_REL_TYPE = "http://schemas.microsoft.com/office/2018/08/relationships/commentsExtensible"
COMMENTS_IDS_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.commentsIds+xml"
COMMENTS_EXTENSIBLE_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.commentsExtensible+xml"


def _norm(text: str) -> str:
    text = text.replace("“", '"').replace("”", '"').replace("’", "'")
    return re.sub(r"\s+", " ", text).strip().lower()


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", text))


def generate_review_timestamps(
    count: int,
    *,
    now: datetime | None = None,
    seed: int | None = None,
) -> list[datetime]:
    """Return ascending same-day local timestamps in [09:00 local, now] (never future)."""
    if count <= 0:
        return []
    now_local = (now if now is not None else datetime.now().astimezone()).astimezone().replace(microsecond=0)
    window_start = now_local.replace(hour=9, minute=0, second=0, microsecond=0)
    if now_local <= window_start:
        day_floor = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        window_start = max(day_floor, now_local - timedelta(minutes=30))
    span = int((now_local - window_start).total_seconds())
    if span <= 0:
        return [now_local] * count
    rng = random.Random(seed)
    if count == 1:
        return [window_start + timedelta(seconds=rng.randint(0, span))]
    if span >= count:
        offsets = sorted(rng.sample(range(span + 1), count))
    else:
        offsets = sorted(rng.randint(0, span) for _ in range(count))
    return [window_start + timedelta(seconds=off) for off in offsets]


def _fresh_hex_id(used: set[str], rng: random.Random) -> str:
    while True:
        candidate = f"{rng.randint(1, 0x7FFFFFFE):08X}"
        if candidate not in used:
            used.add(candidate)
            return candidate


def sync_comment_ooxml_timestamps(
    docx_path: Path,
    comment_dates_utc: dict[str, str],
    *,
    seed: int | None = None,
) -> None:
    """Align w:date in comments.xml with w16cex:dateUtc in commentsExtensible.xml."""
    if not comment_dates_utc:
        return
    rng = random.Random(seed)
    with zipfile.ZipFile(docx_path, "r") as zin:
        entries = [(info, zin.read(info.filename)) for info in zin.infolist()]
    parts = {info.filename: data for info, data in entries}
    if "word/comments.xml" not in parts:
        return

    comments_root = etree.fromstring(parts["word/comments.xml"])
    used_para_ids: set[str] = set()
    for p in comments_root.findall(f".//{{{W_NS}}}p"):
        pid = p.get(f"{{{W14_NS}}}paraId")
        if pid:
            used_para_ids.add(pid.upper())

    target_paras: list[tuple[str, str]] = []
    for comment_el in comments_root.findall(f"{{{W_NS}}}comment"):
        cid = comment_el.get(f"{{{W_NS}}}id")
        if cid not in comment_dates_utc:
            continue
        utc_iso = comment_dates_utc[cid]
        comment_el.set(f"{{{W_NS}}}date", utc_iso)
        first_p = comment_el.find(f"{{{W_NS}}}p")
        if first_p is not None:
            para_id = first_p.get(f"{{{W14_NS}}}paraId")
            if not para_id:
                para_id = _fresh_hex_id(used_para_ids, rng)
                first_p.set(f"{{{W14_NS}}}paraId", para_id)
            if not first_p.get(f"{{{W14_NS}}}textId"):
                first_p.set(f"{{{W14_NS}}}textId", "77777777")
            target_paras.append((para_id.upper(), utc_iso))

    parts["word/comments.xml"] = etree.tostring(
        comments_root, xml_declaration=True, encoding="UTF-8", standalone=True
    )

    if "word/commentsIds.xml" in parts:
        ids_root = etree.fromstring(parts["word/commentsIds.xml"])
    else:
        ids_root = etree.Element(f"{{{W16CID_NS}}}commentsIds", nsmap={"w16cid": W16CID_NS})

    para_to_durable: dict[str, str] = {}
    used_durables: set[str] = set()
    for el in ids_root.findall(f"{{{W16CID_NS}}}commentId"):
        pid = (el.get(f"{{{W16CID_NS}}}paraId") or "").upper()
        did = (el.get(f"{{{W16CID_NS}}}durableId") or "").upper()
        if pid and did:
            para_to_durable[pid] = did
            used_durables.add(did)

    if "word/commentsExtensible.xml" in parts:
        ext_root = etree.fromstring(parts["word/commentsExtensible.xml"])
    else:
        ext_root = etree.Element(f"{{{W16CEX_NS}}}commentsExtensible", nsmap={"w16cex": W16CEX_NS})

    durable_to_ext: dict[str, etree._Element] = {}
    for el in ext_root.findall(f"{{{W16CEX_NS}}}commentExtensible"):
        did = (el.get(f"{{{W16CEX_NS}}}durableId") or "").upper()
        if did:
            durable_to_ext[did] = el
            used_durables.add(did)

    for para_id, utc_iso in target_paras:
        durable_id = para_to_durable.get(para_id)
        if not durable_id:
            durable_id = _fresh_hex_id(used_durables, rng)
            para_to_durable[para_id] = durable_id
            el = etree.SubElement(ids_root, f"{{{W16CID_NS}}}commentId")
            el.set(f"{{{W16CID_NS}}}paraId", para_id)
            el.set(f"{{{W16CID_NS}}}durableId", durable_id)
        ext_el = durable_to_ext.get(durable_id)
        if ext_el is None:
            ext_el = etree.SubElement(ext_root, f"{{{W16CEX_NS}}}commentExtensible")
            ext_el.set(f"{{{W16CEX_NS}}}durableId", durable_id)
            durable_to_ext[durable_id] = ext_el
        ext_el.set(f"{{{W16CEX_NS}}}dateUtc", utc_iso)

    parts["word/commentsIds.xml"] = etree.tostring(
        ids_root, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    parts["word/commentsExtensible.xml"] = etree.tostring(
        ext_root, xml_declaration=True, encoding="UTF-8", standalone=True
    )

    if "[Content_Types].xml" in parts:
        ct_root = etree.fromstring(parts["[Content_Types].xml"])
        existing_parts = {el.get("PartName") for el in ct_root.findall(f"{{{CT_NS}}}Override")}
        for part_name, ctype in (
            ("/word/commentsIds.xml", COMMENTS_IDS_CONTENT_TYPE),
            ("/word/commentsExtensible.xml", COMMENTS_EXTENSIBLE_CONTENT_TYPE),
        ):
            if part_name not in existing_parts:
                ov = etree.SubElement(ct_root, f"{{{CT_NS}}}Override")
                ov.set("PartName", part_name)
                ov.set("ContentType", ctype)
        parts["[Content_Types].xml"] = etree.tostring(
            ct_root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    rels_path = "word/_rels/document.xml.rels"
    if rels_path in parts:
        rels_root = etree.fromstring(parts[rels_path])
        existing_types = {el.get("Type") for el in rels_root.findall(f"{{{REL_NS}}}Relationship")}
        existing_rids = {el.get("Id") for el in rels_root.findall(f"{{{REL_NS}}}Relationship")}
        next_num = 1
        for rel_type, target in (
            (COMMENTS_IDS_REL_TYPE, "commentsIds.xml"),
            (COMMENTS_EXTENSIBLE_REL_TYPE, "commentsExtensible.xml"),
        ):
            if rel_type not in existing_types:
                while f"rId{next_num}" in existing_rids:
                    next_num += 1
                rid = f"rId{next_num}"
                existing_rids.add(rid)
                rel = etree.SubElement(rels_root, f"{{{REL_NS}}}Relationship")
                rel.set("Id", rid)
                rel.set("Type", rel_type)
                rel.set("Target", target)
        parts[rels_path] = etree.tostring(
            rels_root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    tmp_zip = docx_path.with_name(docx_path.name + ".sync.tmp")
    existing_names = [info.filename for info, _ in entries]
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info, _ in entries:
            zout.writestr(info, parts[info.filename])
        for extra_name in ("word/commentsIds.xml", "word/commentsExtensible.xml"):
            if extra_name not in existing_names and extra_name in parts:
                zout.writestr(extra_name, parts[extra_name])
    tmp_zip.replace(docx_path)


def iter_paragraphs(container):
    """Yield body paragraphs and table-cell paragraphs in document order."""
    from docx.text.paragraph import Paragraph

    for block in container.iter_inner_content():
        if isinstance(block, Paragraph):
            yield block
            continue
        seen_cells = set()
        for row in block.rows:
            for cell in row.cells:
                if cell._tc not in seen_cells:
                    seen_cells.add(cell._tc)
                    yield from iter_paragraphs(cell)


def _narrow_by_shell(candidates, shell_locator: str):
    """Narrow paragraphs to the block for a uniquely matched shell heading."""
    target = _norm(shell_locator)
    if not target:
        return candidates, None
    starts = [
        index for index, paragraph in enumerate(candidates)
        if len(paragraph.text) < 240 and target in _norm(paragraph.text)
    ]
    if len(starts) != 1:
        return candidates, None
    start = starts[0]
    end = next(
        (index for index in range(start + 1, len(candidates))
         if len(candidates[index].text) < 240
         and OUTPUT_HEADING.match(candidates[index].text)
         and target not in _norm(candidates[index].text)),
        len(candidates),
    )
    return candidates[start:end], candidates[start]


def find_anchor(paragraphs, finding, docs, shells):
    """Return (paragraph, method) for a TFL shell finding, or (None, reason)."""
    candidates = [p for p in paragraphs if p.runs and p.text.strip()]
    shell_evidence = [
        ev for ev in finding.get("evidence", [])
        if docs.get(ev["doc_id"], {}).get("role") == "shell"
    ]
    shell_targets = [shells[tid] for tid in finding.get("target_ids", []) if tid in shells]

    heading = None
    scoped = candidates
    if len(shell_targets) == 1:
        scoped, heading = _narrow_by_shell(candidates, shell_targets[0]["locator"])

    for ev in shell_evidence:
        excerpt = _norm(ev.get("text", ""))
        if not excerpt:
            continue
        matches = [p for p in scoped if excerpt in _norm(p.text)]
        if len(matches) == 1:
            return matches[0], "excerpt"
        if len(matches) > 1:
            return None, "ambiguous-excerpt"

    if heading is not None:
        return heading, "shell-heading"

    for ev in shell_evidence:
        loc = _norm(ev.get("locator", ""))
        if not loc:
            continue
        matches = [p for p in candidates if len(p.text) < 240 and loc in _norm(p.text)]
        if len(matches) == 1:
            return matches[0], "locator"

    return None, "no-match"


def comment_text(f, style: str = "sponsor") -> str:
    comment = f["comment"].strip()
    rationale = f.get("rationale", "").strip()
    recommendation = f.get("recommendation", "").strip()
    reading_a = f.get("reading_a", "").strip()
    reading_b = f.get("reading_b", "").strip()

    if style == "structured":
        targets = ", ".join(f.get("target_ids", []))
        parts = [f"[{f['id']} | {f['priority']} | {f['type']} | {targets}]", comment]
        if reading_a and reading_b:
            parts.append(f"Reading A: {reading_a}\nReading B: {reading_b}")
        if rationale:
            parts.append(f"Rationale: {rationale}")
        if recommendation:
            parts.append(f"Recommendation: {recommendation}")
        return "\n".join(parts)

    parts = [comment]
    if reading_a and reading_b:
        if _has_cjk(comment + rationale):
            parts.append(f"可能理解一：{reading_a}；可能理解二：{reading_b}。")
        else:
            parts.append(f"Reading A: {reading_a}; Reading B: {reading_b}.")
    if rationale and _norm(rationale) not in _norm(comment):
        parts.append(rationale)
    if recommendation and _norm(recommendation) not in _norm("\n".join(parts)):
        parts.append(recommendation)
    return "\n".join(parts)


def annotate(
    input_path: Path,
    shell_path: Path,
    out_path: Path,
    min_priority: str,
    author: str,
    initials: str,
    style: str = "sponsor",
    *,
    now: datetime | None = None,
    seed: int | None = None,
) -> dict:
    import docx

    checklist = yaml.safe_load(builder.CHECKLIST.read_text(encoding="utf-8"))
    bundle = json.loads(input_path.read_text(encoding="utf-8-sig"))
    checklist = builder.extend_checklist(bundle, checklist)
    _, docs, shells, analyses = builder.intake(bundle, checklist)
    plan = list(builder.plan_checks(docs, shells, analyses, checklist))
    findings_map, _ = builder.validate(bundle, docs, shells, analyses, plan)

    limit = RANK[min_priority]
    selected = sorted(
        (f for f in findings_map.values() if RANK.get(f["priority"], 4) <= limit),
        key=lambda f: (RANK.get(f["priority"], 4), f["id"]),
    )

    doc = docx.Document(str(shell_path))
    paragraphs = list(iter_paragraphs(doc))
    result = {"anchored": [], "unanchored": []}
    added_comments = []
    for f in selected:
        para, method = find_anchor(paragraphs, f, docs, shells)
        if para is None:
            result["unanchored"].append(f["id"])
            continue
        comment = doc.add_comment(para.runs, text=comment_text(f, style=style), author=author, initials=initials)
        added_comments.append(comment)
        result["anchored"].append((f["id"], method))

    if result["unanchored"]:
        first = next((p for p in paragraphs if p.runs and p.text.strip()), None)
        if first is not None:
            is_zh = any(_has_cjk(f["comment"] + f.get("rationale", "")) for f in selected)
            if is_zh:
                summary = (
                    "以下审阅意见未能自动定位至样表具体位置（含跨表共性问题或缺失输出），请结合审阅台账一并核对："
                    + "、".join(result["unanchored"])
                )
            else:
                summary = (
                    "Comments that could not be anchored to a single shell location (including "
                    "cross-shell or missing-output comments; see the issue log): "
                    + ", ".join(result["unanchored"])
                )
            added_comments.append(doc.add_comment(first.runs, text=summary, author=author, initials=initials))

    timestamps = generate_review_timestamps(len(added_comments), now=now, seed=seed)
    comment_dates_utc: dict[str, str] = {}
    for comment, ts_local in zip(added_comments, timestamps):
        utc_iso = ts_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        comment._comment_elm.set(f"{{{W_NS}}}date", utc_iso)
        comment_dates_utc[str(comment.comment_id)] = utc_iso

    tmp = out_path.with_name(out_path.name + ".tmp")
    doc.save(str(tmp))
    sync_comment_ooxml_timestamps(tmp, comment_dates_utc, seed=seed)
    tmp.replace(out_path)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--shell", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--confirmed", action="store_true",
                        help="Required: the user explicitly confirmed docx output.")
    parser.add_argument("--min-priority", default="all", choices=list(RANK))
    parser.add_argument("--author", default="Khalid Yin")
    parser.add_argument("--initials", default="KY")
    parser.add_argument("--style", default="sponsor", choices=STYLES)
    args = parser.parse_args(argv)

    if not args.confirmed:
        print("Refusing to run: docx output needs explicit user confirmation (--confirmed).")
        return 2
    if args.shell.suffix.lower() != ".docx":
        print("The TFL shell document must be a .docx file.")
        return 1
    if args.out.resolve() == args.shell.resolve():
        print("Output path must differ from the input shell file.")
        return 1
    if args.out.exists():
        print(f"Refusing to overwrite existing file: {args.out}")
        return 1
    try:
        res = annotate(args.input, args.shell, args.out, args.min_priority,
                       args.author, args.initials, style=args.style)
    except (ValueError, OSError) as exc:
        print(f"REJECTED: {exc}")
        return 1
    print(f"WROTE: {args.out}")
    print(f"  anchored: {len(res['anchored'])} {res['anchored']}")
    print(f"  unanchored: {len(res['unanchored'])} {res['unanchored']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
